#!/usr/bin/env python3
"""Run the strict, manual Linux qualification inside one fo-lab lease."""
from __future__ import annotations

import argparse
import contextlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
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


REQUIRED_PHASES = ('tools-preflight', 'install-candidate', 'smoke-and-tools', 'cpu-stress',
                   'memory-integrity', 'ufs-file-integrity', 'ethernet-bidirectional',
                   'kernel-selftests', 'post-stress-health', 'planned-reboot')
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


def check_junit(path, expected_count):
    cases = ET.parse(path).getroot().findall('.//testcase')
    if len(cases) != expected_count:
        raise Failure(f'expected {expected_count} device checks, collected {len(cases)}')
    if any(c.find(tag) is not None for c in cases for tag in ('failure', 'error', 'skipped')):
        raise Failure('mandatory device check failed, errored, or skipped')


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
        self.remote = '/var/tmp/fo-nightly-' + uuid.uuid4().hex[:12]
        self.run_id = self.remote.rsplit('-', 1)[1]
        self.env = os.environ.copy()
        self.env['PYTHONUNBUFFERED'] = '1'
        self.known_hosts = self.output / '.known_hosts'
        self.current_phase = 'setup'

    def remaining(self, cap):
        remaining = self.deadline - time.time()
        if remaining <= 0:
            raise Failure('overall test deadline reached; restore must continue independently')
        return min(cap, remaining)

    def command(self, argv, label, timeout=60, input=None, check=True):
        with (self.output / f'{label}.log').open('ab') as log:
            log.write(('COMMAND ' + shlex.join(argv) + '\n').encode())
            proc = subprocess.run(argv, input=input, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, env=self.env,
                                  timeout=self.remaining(timeout))
            log.write(safe_output(proc.stdout, self.secrets))
        if check and proc.returncode:
            tail = safe_output(proc.stdout, self.secrets).decode(errors='replace')[-1200:]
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
        result = {'name': name, 'status': 'passed', 'seconds': 0}
        print(f'[{time.strftime("%H:%M:%S", time.gmtime())} UTC] {name}', flush=True)
        try:
            yield
        except BaseException as error:
            result.update(status='failed', error=str(error))
            raise
        finally:
            result['seconds'] = round(time.monotonic() - began, 3)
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
        return self.ssh(shlex.join(argv), 'dut-' + name, timeout)

    def device_smoke(self, label):
        config = self.command(['fo', 'labgrid-env'], f'{label}-labgrid').stdout.decode().strip()
        junit = self.output / f'{label}-devices.xml'
        self.command(['pytest', 'tests/preparation/test_linux_devices.py', '-v',
                      '--lg-env', config, '--junitxml=' + str(junit)], label, timeout=240)
        check_junit(junit, 21)
        # The existing collector intentionally writes its evidence to test-results.
        for name in ('linux-devices.json', 'dmesg.txt', 'devices_deferred.txt'):
            original = Path('test-results') / name
            if original.exists():
                shutil.copyfile(original, self.output / f'{label}-{name}')

    def validate_tools(self, revision):
        tools_dir = Path(self.args.tools_dir).resolve()
        tools_manifest = read_json(tools_dir / 'manifest.json')
        if tools_manifest.get('kernel_revision') != revision:
            raise Failure('prepared selftests do not match selected kernel revision; rebuild nightly tools')
        shutil.copyfile(tools_dir / 'manifest.json', self.output / 'tools-manifest.json')
        # The build creates this checksum list for the complete staged runtime.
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
            with archive.open('rb') as payload, (self.output / 'upload-tools.log').open('wb') as log:
                proc = subprocess.run(self.ssh_argv(shlex.join(['tar', '-xzf', '-', '-C', self.remote])),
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

    def network_test(self):
        for direction in ('forward', 'reverse'):
            command = shlex.join(['sudo', '-n', 'env',
                f'PATH={self.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                'python3', self.remote + '/dut_runner.py', '--output',
                self.remote + '/results', 'network-server',
                '--bind', self.network['address'], '--port', '5207', '--timeout', '100'])
            with (self.output / f'network-server-{direction}.log').open('wb') as log:
                server = subprocess.Popen(self.ssh_argv(command), env=self.env, stdout=log, stderr=log)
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
                write_json(path, redact(read_json(path)))
        destination = self.output / 'dut-evidence.tar.gz'
        partial = self.output / 'dut-evidence.tar.gz.partial'
        try:
            # A reused output directory must not expose an earlier run's archive.
            destination.unlink(missing_ok=True)
            partial.unlink(missing_ok=True)
            if self.network:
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
            write_json(self.output / 'probe-evidence.json', {
                **exported, 'raw_captures_retained_on_lab_host': True,
                'note': 'Raw UART streams and serial.jsonl are never exported; they can contain console credentials.'})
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

    def run(self):
        candidate_dir = Path(self.args.candidate_dir)
        candidate, provenance = read_json(candidate_dir / 'candidate.json'), read_json(candidate_dir / 'provenance.json')
        expected = candidate['linux']['expect']
        for name in ('candidate.json', 'provenance.json'):
            shutil.copyfile(candidate_dir / name, self.output / name)
        try:
            with self.phase('tools-preflight'):
                self.validate_tools(provenance['kernel']['revision'])
            with self.phase('install-candidate'):
                self.command(['fo', 'state', 'dut0', 'linux', '--report', str(self.output / 'initial.json')],
                             'initial-state', timeout=240)
                initial = read_json(self.output / 'initial.json')
                write_json(self.output / 'initial.json', redact(initial))
                if initial.get('ok') is not True:
                    raise Failure('initial baseline was not ready')
                self.command(['fo', 'upload', str(candidate_dir / 'bundle.tar.zst')], 'upload', timeout=300)
                self.command(['fo', 'prepare', 'dut0', '--manifest', str(candidate_dir / 'candidate.json'),
                              '--state', 'linux', '--report', str(self.output / 'prepared.json')],
                             'prepare', timeout=1500)
                prepared = read_json(self.output / 'prepared.json')
                write_json(self.output / 'prepared.json', redact(prepared))
                check_prepare(candidate, prepared)
                lease, self.network = network_from_lease(os.environ.get('FO_LEASE', '/run/fo/lease.json'))
                write_json(self.output / 'lease-summary.json', {k: lease[k] for k in ('lease', 'slot') if k in lease})
            with self.phase('smoke-and-tools'):
                before = self.identity(expected, 'before')
                response = self.command(['fo', 'uart', 'dut0', 'mcu-cli', 'device_info', '--timeout', '15'],
                                        'mcu-identity', timeout=25).stdout.decode()
                mcu = initial['report']['versions']['mcu']['rp2350_firmware_commit']
                if mcu not in response or 'rp2350_hardware_uid' not in response:
                    raise Failure('MCU identity changed or CLI unavailable after Linux installation')
                self.device_smoke('before')
                self.upload_tools(provenance['kernel']['revision'])
                self.remote_stage('baseline', timeout=90)
            with self.phase('cpu-stress'):
                if self.remaining(CPU_ADMISSION_SECONDS) < CPU_ADMISSION_SECONDS:
                    raise Failure('insufficient overall budget: mandatory workloads require a 15-minute reserve')
                self.remote_stage('cpu', '--seconds', '120', timeout=160)
            with self.phase('memory-integrity'):
                self.remote_stage('memory', '--memory', '16M', '--iterations', '1', '--timeout', '60', timeout=90)
            with self.phase('ufs-file-integrity'):
                self.remote_stage('storage', '--size-mib', '128', '--timeout', '60', timeout=90)
            with self.phase('ethernet-bidirectional'):
                self.network_test()
            with self.phase('kernel-selftests'):
                self.remote_stage('selftests', '--selftest-dir', self.remote + '/tools/selftests', timeout=630)
            with self.phase('post-stress-health'):
                self.remote_stage('final-check', timeout=90)
                after = self.identity(expected, 'after-stress')
                if after['boot_id'] != before['boot_id']:
                    raise Failure('unexpected reboot during workloads')
                self.device_smoke('after-stress')
            with self.phase('planned-reboot'):
                after_reboot = self.reboot(expected, before['boot_id'])
                self.remote_stage('final-check', '--expected-boot-id', after_reboot['boot_id'], timeout=90)
                self.device_smoke('after-reboot')
                self.command(['fo', 'wait', 'dut0', 'dut-usb', '--timeout', '30'], 'usb-after-reboot', timeout=35)
        finally:
            self.collect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate-dir', required=True)
    parser.add_argument('--tools-dir', default='/opt/nightly-tools')
    parser.add_argument('--output', default='test-results')
    parser.add_argument('--started-at', type=float)
    parser.add_argument('--timeout-seconds', type=int, default=2700)
    args = parser.parse_args()
    def interrupted(signum, frame):
        raise Failure(f'run interrupted by signal {signum}')
    signal.signal(signal.SIGTERM, interrupted)
    suite = Suite(args)
    try:
        suite.run()
    except (Exception, KeyboardInterrupt) as error:
        print(f'Nightly failed: {error}', file=sys.stderr, flush=True)
        return 1
    return 0 if complete(suite.results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
