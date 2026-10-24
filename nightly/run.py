#!/usr/bin/env python3
"""Run the strict Linux + MCU integration qualification inside one fo-lab lease."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import uuid
import xml.etree.ElementTree as ET

try:
    from .evidence import export_probe_events, scrub_json, scrub_text
except ImportError:
    from evidence import export_probe_events, scrub_json, scrub_text


class Failure(RuntimeError):
    pass


REQUIRED_PHASES = ('tools-preflight', 'install-candidate', 'mcu-runtime', 'smoke-and-tools', 'cpu-stress',
                   'memory-integrity', 'ufs-file-integrity', 'ethernet-bidirectional', 'wifi-connectivity',
                   'kernel-selftests', 'post-stress-health', 'planned-reboot', 'mcu-after-reboot')
WORKLOAD_PROFILE = 'peak-smoke'
CPU_ADMISSION_SECONDS = 15 * 60
WORKLOAD_PARAMETERS = {
    'cpu': {'seconds': 120, 'workers': 'all', 'method': 'all', 'verify': True},
    'memory': {'budget_seconds': 60, 'vm_seconds': 45, 'vm_workers': 2,
               'vm_total_mib': 512, 'verify': True, 'memtester_mib': 16, 'memtester_iterations': 1},
    'storage': {'budget_seconds': 60, 'size_mib': 128, 'verification': 'crc32c-full-write-read'},
    'network': {'seconds_per_direction': 60, 'directions': ['forward', 'reverse']},
}


def complete(results):
    return ([item['name'] for item in results] == list(REQUIRED_PHASES)
            and all(item['status'] == 'passed' for item in results))


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, indent=2) + '\n')


def redact(value):
    if isinstance(value, dict):
        return {key: ('[redacted]' if any(word in key.lower() for word in
                    ('password', 'secret', 'token')) else redact(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def safe_output(value, secrets=()):
    try:
        value = (json.dumps(redact(json.loads(value)), indent=2) + '\n').encode()
    except (ValueError, UnicodeDecodeError):
        pass
    return scrub_text(value.decode(errors='replace'), secrets).encode()


def sanitize_artifact(path, secrets):
    if path.suffix == '.json':
        write_json(path, scrub_json(read_json(path), secrets))
    elif path.suffix == '.jsonl':
        rows = [scrub_json(json.loads(row), secrets) for row in path.read_text().splitlines()]
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    elif path.suffix == '.xml':
        tree = ET.parse(path)
        for element in tree.iter():
            element.attrib = {key: scrub_text(value, secrets) for key, value in element.attrib.items()}
            for field in ('text', 'tail'):
                value = getattr(element, field)
                if value is not None:
                    setattr(element, field, scrub_text(value, secrets))
        tree.write(path, encoding='utf-8', xml_declaration=True)
    else:
        path.write_text(scrub_text(path.read_text(errors='replace'), secrets))


def require_identity(expected, actual):
    for key in ('BUILD_ID', 'kernel', 'profile'):
        if actual.get(key) != expected[key]:
            raise Failure(f'{key}: expected {expected[key]!r}, observed {actual.get(key)!r}')


def check_prepare(candidate, response):
    if response.get('ok') is not True:
        raise Failure('managed installation failed')
    report = response.get('report', {})
    if report.get('ok') is not True or report.get('state') != 'linux':
        raise Failure('installation did not verify Linux readiness')
    if report.get('manifest') != candidate:
        raise Failure('installation report does not match selected candidate')
    require_identity(candidate['linux']['expect'], report.get('versions', {}).get('linux', {}))
    writes = [s for s in report.get('steps', []) if s.get('name') == 'flash-linux']
    if len(writes) != 1 or writes[0].get('result', {}).get('verified') is not True:
        raise Failure('missing verified Linux write')
    if writes[0]['result'].get('sha256') != candidate['linux']['sha256']:
        raise Failure('written archive digest does not match candidate')


def check_mcu_prepare(candidate, response):
    report = response.get('report', {})
    writes = [step for step in report.get('steps', []) if step.get('name') == 'flash-mcu']
    if (response.get('ok') is not True or report.get('ok') is not True
            or report.get('manifest') != candidate or len(writes) != 1
            or writes[0].get('result', {}).get('verified') is not True
            or writes[0]['result'].get('sha256') != candidate['mcu']['sha256']):
        raise Failure('MCU write/readback verification is missing or mismatched')
    observed = report.get('versions', {}).get('mcu', {})
    if any(observed.get(k) != v for k, v in candidate['mcu']['expect'].items()):
        raise Failure('Installed MCU does not match the selected dev identity')


def network_from_lease(path):
    lease = read_json(path)
    duts = lease.get('duts', [])
    if len(duts) != 1 or duts[0].get('name') != 'dut0':
        raise Failure('nightly requires exactly one leased dut0')
    dut = duts[0]
    if dut.get('state') != 'linux':
        raise Failure('lease is not prepared for Linux')
    for required in ('cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli'):
        if required not in dut.get('uarts', {}):
            raise Failure(f'missing leased UART: {required}')
    if 'dut' not in dut.get('usb', {}):
        raise Failure('DUT USB was not leased')
    network = dut.get('network', {})
    ipaddress.ip_address(network.get('address', ''))
    if not re.fullmatch(r'[a-z_][a-z0-9_-]*', network.get('username', '')):
        raise Failure('invalid lease SSH username')
    return lease, network


def check_iperf(data, minimum_seconds=None):
    if data.get('error'):
        raise Failure(f'iperf3: {data["error"]}')
    for side in ('sum_sent', 'sum_received'):
        result = data.get('end', {}).get(side, {})
        if result.get('bytes', 0) <= 0 or result.get('bits_per_second', 0) <= 0:
            raise Failure(f'iperf3 returned no successful {side} traffic')
        if minimum_seconds is not None and result.get('seconds', 0) < minimum_seconds:
            raise Failure(f'iperf3 {side} stopped before the required measurement interval')


class Suite:
    def __init__(self, args):
        self.args = args
        self.output = Path(args.output).resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.started = float(args.started_at or time.time())
        self.deadline = self.started + args.timeout_seconds
        self.results = []
        self.finalized = False
        self.secrets = []
        self.network = None
        self.remote_created = False
        self.remote = '/var/tmp/fo-nightly-' + uuid.uuid4().hex[:12]
        self.run_id = self.remote.rsplit('-', 1)[1]
        self.env = os.environ.copy()
        self.env['PYTHONUNBUFFERED'] = '1'
        self.known_hosts = self.output / '.known_hosts'
        self.current_phase = 'setup'
        self.reporting = None

    @contextlib.contextmanager
    def command_record(self, argv, label, timeout):
        """Attach command details without turning every subprocess into a step."""
        if self.reporting is None:
            yield
            return
        for secret in self.secrets:
            self.reporting.register_secret(secret)
        record = {'argv': argv, 'timeout_seconds': timeout, 'started_at': time.time()}
        try:
            yield
        finally:
            record['finished_at'] = time.time()
            self.reporting.attach_json(label + ': command', record)

    def remaining(self, cap):
        remaining = self.deadline - time.time()
        if remaining <= 0:
            raise Failure('overall test deadline reached; restore must continue independently')
        return min(cap, remaining)

    def command(self, argv, label, timeout=60, input=None, check=True):
        with self.command_record(argv, label, timeout):
            with (self.output / f'{label}.log').open('ab') as log:
                log.write(safe_output(('COMMAND ' + shlex.join(argv) + '\n').encode(), self.secrets))
                proc = subprocess.run(argv, input=input, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, env=self.env,
                                      timeout=self.remaining(timeout))
                log.write(safe_output(proc.stdout, self.secrets))
            if self.reporting is not None:
                self.reporting.attach_json('Command outcome', {'returncode': proc.returncode})
            if check and proc.returncode:
                # fo readiness/prepare can embed raw console excerpts. Those stay
                # on the lab host; the report receives structured probe faults.
                tail = ('See sanitized controller evidence' if label in {'initial-state', 'prepare', 'mcu-identity'}
                        else safe_output(proc.stdout, self.secrets).decode(errors='replace')[-1200:])
                raise Failure(f'{label}: exit {proc.returncode}: {tail}')
        return proc

    def ssh_argv(self, command):
        if not self.network:
            raise Failure('no prepared SSH lease')
        network = self.network
        port = str(network.get('port', 22))
        args = ['ssh', '-o', 'StrictHostKeyChecking=accept-new', '-o',
                f'UserKnownHostsFile={self.known_hosts}', '-o', 'ConnectTimeout=10',
                '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=3',
                '-p', port, f'{network["username"]}@{network["address"]}', command]
        if network.get('password'):
            self.env['SSHPASS'] = network['password']
            if network['password'] not in self.secrets:
                self.secrets.append(network['password'])
            args = ['sshpass', '-e', *args]
        return args

    def ssh(self, command, label, timeout=60, input=None, check=True):
        return self.command(self.ssh_argv(command), label, timeout, input, check)

    def save_summary(self):
        status = ('passed' if complete(self.results) else 'failed' if self.finalized
                  or any(r['status'] == 'failed' for r in self.results) else 'running')
        data = {'schema': 1, 'started_at': self.started,
                'finished_at': time.time() if self.finalized else None, 'updated_at': time.time(),
                'run_id': self.run_id, 'remote_directory': self.remote,
                'github_run_id': os.getenv('GITHUB_RUN_ID'),
                'workload_profile': WORKLOAD_PROFILE, 'workload_parameters': WORKLOAD_PARAMETERS,
                'budgets': {'controller_seconds': self.args.timeout_seconds,
                            'required_remaining_before_cpu_seconds': CPU_ADMISSION_SECONDS},
                'status': status,
                'restoration': 'pending-external-observer', 'phases': self.results}
        write_json(self.output / 'summary.json', data)
        root = ET.Element('testsuite', name='nightly-linux', tests=str(len(self.results)),
                          failures=str(sum(r['status'] != 'passed' for r in self.results)))
        for result in self.results:
            case = ET.SubElement(root, 'testcase', classname='nightly', name=result['name'],
                                 time=str(result['seconds']))
            if result['status'] != 'passed':
                ET.SubElement(case, 'failure', message=result['error']).text = result['error']
        ET.ElementTree(root).write(self.output / 'nightly.xml', encoding='utf-8', xml_declaration=True)

    @contextlib.contextmanager
    def phase(self, name):
        self.current_phase = name
        began = time.monotonic()
        result = {'name': name, 'status': 'passed', 'seconds': 0, 'started_at': time.time()}
        print(f'[{time.strftime("%H:%M:%S", time.gmtime())} UTC] {name}', flush=True)
        try:
            yield
        except BaseException as error:
            result.update(status='failed', error=str(error))
            raise
        finally:
            result['seconds'] = round(time.monotonic() - began, 3)
            result['finished_at'] = time.time()
            self.results.append(result)
            self.save_summary()

    def identity(self, expected, label):
        script = (
            'import json,platform,pathlib,re; '
            'p=pathlib.Path; '
            'v=dict(l.split("=",1) for l in p("/etc/os-release").read_text().splitlines() '
            'if "=" in l and not l.startswith("#")); '
            'm=p("/proc/mounts").read_text(); '
            'root=next(l.split()[3] for l in m.splitlines() if l.split()[1]=="/"); '
            'profile=re.search(r"(?:^|,)subvol=/@([^,]+)",root); '
            'print(json.dumps({"BUILD_ID":v.get("BUILD_ID","").strip(chr(34)), '
            '"kernel":platform.release(),"arch":platform.machine(), '
            '"profile":profile.group(1) if profile else "", '
            '"boot_id":p("/proc/sys/kernel/random/boot_id").read_text().strip()}))'
        )
        response = self.ssh(shlex.join(['python3', '-c', script]), label)
        observed = json.loads(response.stdout.decode().strip().splitlines()[-1])
        if observed['arch'] != 'aarch64':
            raise Failure('SSH target is not the AArch64 DUT')
        require_identity(expected, observed)
        write_json(self.output / f'{label}.json', observed)
        return observed

    def remote_stage(self, name, *extra, timeout=650):
        argv = ['sudo', '-n', 'env', f'PATH={self.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                'python3', self.remote + '/dut_runner.py', '--output', self.remote + '/results', name, *extra]
        response = self.ssh(shlex.join(argv), 'dut-' + name, timeout)
        if self.reporting is not None:
            # Only this locally authored runner's structured result is attached.
            # fo prepare/state and UART responses are deliberately excluded.
            value = json.loads(response.stdout.decode().strip().splitlines()[-1])
            self.reporting.attach_json('DUT workload result', value)
        return response

    def load_candidate(self):
        candidate_dir = Path(self.args.candidate_dir)
        self.candidate = read_json(candidate_dir / 'candidate.json')
        self.provenance = read_json(candidate_dir / 'provenance.json')
        self.expected = self.candidate['linux']['expect']
        if 'mcu' not in self.candidate:
            raise Failure('Nightly requires an explicitly selected MCU candidate')
        for name in ('candidate.json', 'provenance.json'):
            shutil.copyfile(candidate_dir / name, self.output / name)

    def install_candidate(self):
        candidate_dir = Path(self.args.candidate_dir)
        self.command(['fo', 'state', 'dut0', 'linux', '--report', str(self.output / 'initial.json')],
                     'initial-state', timeout=240)
        self.initial = read_json(self.output / 'initial.json')
        write_json(self.output / 'initial.json', redact(self.initial))
        if self.initial.get('ok') is not True:
            raise Failure('initial baseline was not ready')
        mcu_path = candidate_dir / 'mcu-swd.uf2'
        if (mcu_path.is_symlink() or not mcu_path.is_file()
                or mcu_path.stat().st_size > 32 * 1024**2
                or hashlib.sha256(mcu_path.read_bytes()).hexdigest() != self.candidate['mcu']['sha256']):
            raise Failure('Selected MCU image is missing or has a different SHA-256')
        self.command(['fo', 'upload', str(mcu_path)], 'upload-mcu', timeout=60)
        self.command(['fo', 'upload', str(candidate_dir / 'bundle.tar.zst')], 'upload', timeout=300)
        self.command(['fo', 'prepare', 'dut0', '--manifest', str(candidate_dir / 'candidate.json'),
                      '--state', 'linux', '--report', str(self.output / 'prepared.json')],
                     'prepare', timeout=1500)
        prepared = read_json(self.output / 'prepared.json')
        write_json(self.output / 'prepared.json', redact(prepared))
        check_prepare(self.candidate, prepared)
        lease, self.network = network_from_lease(os.environ.get('FO_LEASE', '/run/fo/lease.json'))
        write_json(self.output / 'lease-summary.json', {k: lease[k] for k in ('lease', 'slot') if k in lease})

    def check_mcu_identity(self, checkpoint='before'):
        from nightly.mcu import identity
        uid = self.initial['report']['versions']['mcu']['rp2350_hardware_uid']
        return self.mcu_check('device_info', identity, self.candidate['mcu']['expect'], uid,
                              checkpoint=checkpoint)

    def mcu_check(self, command, parser, *args, checkpoint='before', timeout=15):
        response = self.command(['fo', 'uart', 'dut0', 'mcu-cli', command, '--timeout', str(timeout)],
                                'mcu-' + checkpoint + '-' + command.replace(' ', '-'),
                                timeout=timeout + 10)
        text = safe_output(response.stdout, self.secrets).decode(errors='replace')
        if self.reporting is not None:
            self.reporting.attach_text('MCU ' + command + ' response', text)
        try:
            value = parser(text, *args)
        except ValueError as error:
            raise AssertionError('MCU ' + command + ': ' + str(error)) from None
        if self.reporting is not None:
            self.reporting.attach_json('MCU ' + command + ' result', value)
        write_json(self.output / ('mcu-' + checkpoint + '-' + command.replace(' ', '-') + '.json'), value)
        return value

    def device_inventory(self, checkpoint):
        """Collect once per checkpoint; existing device assertions run in pytest."""
        self.ssh('udevadm settle --timeout=30', checkpoint + '-udev', timeout=35)
        script = (Path(__file__).resolve().parents[1] / 'system_tests/checks/linux_inventory.py').read_text()
        result = self.ssh(shlex.join(['sudo', '-n', 'python3', '-c', script]), checkpoint + '-inventory', timeout=45)
        snapshot = json.loads(result.stdout.decode().strip().splitlines()[-1])
        write_json(self.output / f'{checkpoint}-linux-devices.json', snapshot)
        for name in ('dmesg', 'devices_deferred'):
            value = snapshot.get('diagnostics', {}).get(name, {})
            text = value.get('stdout', '') + value.get('stderr', '') + value.get('error', '')
            (self.output / f'{checkpoint}-{name}.txt').write_text(scrub_text(text, self.secrets))
        if self.reporting is not None:
            self.reporting.attach_json('Device inventory', snapshot['devices'])
        return snapshot['devices']

    def validate_tools(self, revision):
        tools_dir = Path(self.args.tools_dir).resolve()
        tools_manifest = read_json(tools_dir / 'manifest.json')
        if tools_manifest.get('kernel_revision') != revision:
            raise Failure('prepared selftests do not match selected kernel revision; rebuild nightly tools')
        shutil.copyfile(tools_dir / 'manifest.json', self.output / 'tools-manifest.json')
        # The build creates this checksum list for the complete staged runtime.
        with self.command_record(['sha256sum', '-c', 'SHA256SUMS'], 'Verify tool bundle checksums', 120):
            verified = subprocess.run(['sha256sum', '-c', 'SHA256SUMS'], cwd=tools_dir,
                                      capture_output=True, text=True, timeout=120)
            (self.output / 'tools-checksums.log').write_text(verified.stdout + verified.stderr)
            if verified.returncode:
                raise Failure('prepared tools checksum verification failed')
        return tools_dir

    def upload_tools(self, revision):
        tools_dir = self.validate_tools(revision)
        archive = Path(os.getenv('RUNNER_TEMP', '/tmp')) / ('nightly-tools-' + self.run_id + '.tar.gz')
        try:
            with tarfile.open(archive, 'w:gz') as tar:
                tar.add(tools_dir, arcname='tools')
                tar.add(Path(__file__).with_name('dut_runner.py'), arcname='dut_runner.py')
            self.ssh(shlex.join(['mkdir', '-p', self.remote]), 'create-workspace')
            self.remote_created = True
            argv = self.ssh_argv(shlex.join(['tar', '-xzf', '-', '-C', self.remote]))
            with archive.open('rb') as payload, (self.output / 'upload-tools.log').open('wb') as log, \
                    self.command_record(argv, 'Upload verified workload tools', 240):
                proc = subprocess.run(argv,
                                      stdin=payload, stdout=log, stderr=log, env=self.env,
                                      timeout=self.remaining(240))
                if proc.returncode:
                    raise Failure('copying tools to DUT failed')
            self.ssh(shlex.join(['sudo', '-n', 'true']), 'sudo-preflight')
            self.ssh('cd ' + shlex.quote(self.remote + '/tools')
                     + ' && sha256sum -c --quiet SHA256SUMS'
                     + ' && bin/stress-ng --version && bin/fio --version && bin/iperf3 --version',
                     'dut-tools-preflight', timeout=120)
        finally:
            archive.unlink(missing_ok=True)

    def network_test(self, direction=None):
        directions = ('forward', 'reverse') if direction is None else (direction,)
        if any(value not in ('forward', 'reverse') for value in directions):
            raise ValueError('unknown network direction')
        for direction in directions:
            command = shlex.join(['sudo', '-n', 'env',
                f'PATH={self.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                'python3', self.remote + '/dut_runner.py', '--output',
                self.remote + '/results', 'network-server',
                '--bind', self.network['address'], '--port', '5207', '--timeout', '100'])
            server_argv = self.ssh_argv(command)
            with (self.output / f'network-server-{direction}.log').open('wb') as log, \
                    self.command_record(server_argv, 'One-off Ethernet server: ' + direction, 100):
                server = subprocess.Popen(server_argv, env=self.env, stdout=log, stderr=log)
                try:
                    time.sleep(2)
                    if server.poll() is not None:
                        raise Failure('iperf3 server exited before the test')
                    args = ['iperf3', '-c', self.network['address'], '-p', '5207', '-t', '60',
                            '-J', '--connect-timeout', '10000', '-P', '2']
                    if direction == 'reverse':
                        args += ['-R']
                    proc = self.command(args, 'iperf-' + direction, timeout=85)
                    data = json.loads(proc.stdout)
                    write_json(self.output / f'iperf-{direction}.json', data)
                    check_iperf(data, minimum_seconds=59)
                    if server.wait(timeout=self.remaining(20)):
                        raise Failure('iperf3 server did not complete successfully')
                finally:
                    if server.poll() is None:
                        server.terminate()
                        try:
                            server.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            server.kill()
                            server.wait(timeout=5)

    def reboot(self, expected, old_boot):
        self.ssh(shlex.join(['sudo', '-n', 'systemd-run', '--unit=fo-nightly-reboot-' + self.run_id,
                            '--on-active=2s', 'systemctl', 'reboot']), 'request-reboot')
        deadline = min(self.deadline, time.time() + 240)
        while time.time() < deadline:
            time.sleep(5)
            try:
                observed = self.identity(expected, 'after-reboot')
                if observed['boot_id'] != old_boot:
                    return observed
            except (Failure, subprocess.TimeoutExpired, ValueError):
                continue
        raise Failure('planned reboot did not return the candidate via SSH within 240 seconds')

    def collect(self):
        # Evidence has its own bounded grace period; hardware recovery is owned by fo-lab.
        self.finalized = True
        self.deadline = max(self.deadline, time.time() + 180)
        for name in ('initial.json', 'prepared.json'):
            path = self.output / name
            if path.exists():
                try:
                    write_json(path, redact(read_json(path)))
                except (OSError, ValueError):
                    # Interrupted fo prepare can leave partial JSON. Do not
                    # retain an unsanitizable fragment or lose console evidence.
                    path.unlink(missing_ok=True)
                    self.results.append({'name': 'preparation-evidence', 'status': 'failed',
                                         'seconds': 0, 'error': f'Incomplete preparation evidence: {name}'})
        destination = self.output / 'dut-evidence.tar.gz'
        partial = self.output / 'dut-evidence.tar.gz.partial'
        try:
            # A reused output directory must not expose an earlier run's archive.
            destination.unlink(missing_ok=True)
            partial.unlink(missing_ok=True)
            if self.network and self.remote_created:
                command = shlex.join(['sudo', '-n', 'tar', '-czf', '-', '-C', self.remote,
                                     '--exclude=tools', '--exclude=dut_runner.py', '.'])
                with partial.open('wb') as stream, (self.output / 'collect.log').open('wb') as err:
                    proc = subprocess.run(self.ssh_argv(command), stdout=stream, stderr=err,
                                          env=self.env, timeout=100)
                    if proc.returncode:
                        raise Failure('DUT evidence download failed')
                partial.replace(destination)
        except Exception as error:
            self.results.append({'name': 'evidence', 'status': 'failed', 'seconds': 0,
                                 'error': str(error)})
        finally:
            partial.unlink(missing_ok=True)
        log_dir = os.getenv('FO_LOG_DIR')
        try:
            if not log_dir:
                raise Failure('FO_LOG_DIR is required to verify console fault coverage')
            lease = read_json(os.environ.get('FO_LEASE', '/run/fo/lease.json'))
            if not isinstance(lease, dict) or not isinstance(lease.get('duts'), list):
                raise Failure('Invalid lease contract for console fault coverage')
            for dut in lease['duts']:
                network = dut.get('network') if isinstance(dut, dict) else None
                password = network.get('password') if isinstance(network, dict) else None
                if isinstance(password, str) and password and password not in self.secrets:
                    self.secrets.append(password)
            exported = export_probe_events(log_dir, self.output / 'debug-probe-events',
                                           self.secrets, lease=lease)
            from reporting.evidence import transcripts
            from reporting.sanitize import Sanitizer
            transcript_manifest = transcripts(log_dir, self.output / 'diagnostic-transcripts',
                                              Sanitizer(self.secrets), lease=lease)
            write_json(self.output / 'probe-evidence.json', {
                **exported, 'transcripts': transcript_manifest,
                'raw_captures_retained_on_lab_host': True,
                'note': 'Decoded diagnostic transcripts are scrubbed before export; raw binaries and serial.jsonl remain on the lab host.'})
            if exported.get('faults'):
                self.results.append({'name': 'console-faults', 'status': 'failed', 'seconds': 0,
                                     'error': f'{len(exported["faults"])} console fault events during this lease; see probe-evidence.json'})
        except (OSError, ValueError, Failure) as error:
            self.results.append({'name': 'probe-evidence', 'status': 'failed', 'seconds': 0,
                                 'error': str(error)})
        self.known_hosts.unlink(missing_ok=True)
        self.save_summary()
        # SSH banners and exception context may repeat a console password.
        # The DUT tar contains only locally produced workload diagnostics.
        for path in self.output.rglob('*'):
            if path.is_file() and path.suffix in ('.log', '.txt', '.json', '.jsonl', '.xml'):
                sanitize_artifact(path, self.secrets)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate-dir', required=True)
    parser.add_argument('--tools-dir', default='tools')
    parser.add_argument('--output', default='test-results')
    parser.add_argument('--started-at', type=float)
    parser.add_argument('--timeout-seconds', type=int, default=2700)
    parser.add_argument('--no-html', action='store_true',
                        help='CI: render the report in the workflow final reporting step')
    args = parser.parse_args(argv)
    # Native pytest is the only qualification execution path.
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from reporting.run import main as pytest_main
    parameters = json.dumps(WORKLOAD_PARAMETERS, sort_keys=True, separators=(',', ':'))
    profile = 'cpu120-' + hashlib.sha256(parameters.encode()).hexdigest()[:12]
    options = ['--suite', 'nightly-linux', '--results', str(Path(args.output).resolve())]
    if args.no_html:
        options += ['--no-html']
    options += ['--',
               str(root / 'tests/integration/test_nightly.py'), '-v',
               '--nightly-candidate-dir', str(Path(args.candidate_dir).resolve()),
               '--nightly-tools-dir', str(Path(args.tools_dir).resolve()),
               '--nightly-output', str(Path(args.output).resolve()),
               '--nightly-timeout-seconds', str(args.timeout_seconds),
               '--fo-workload-profile', profile]
    if args.started_at is not None:
        options += ['--nightly-started-at', str(args.started_at)]
    return pytest_main(options)


if __name__ == '__main__':
    raise SystemExit(main())
