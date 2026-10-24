#!/usr/bin/env python3
"""Run the strict Linux + MCU integration qualification inside one fo-lab lease."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time
import uuid
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from .evidence import export_probe_events, scrub_json, scrub_text
except ImportError:
    from evidence import export_probe_events, scrub_json, scrub_text


from system_tests.artifacts import read_json, write_json
from system_tests.contracts import require_identity, check_prepare, check_mcu_prepare, network_from_lease, check_iperf
from system_tests.errors import Failure
from system_tests.transport import Commands, redact, safe_output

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
        self.commands = Commands(self)
        from system_tests.dut import Dut
        self.dut = Dut(self)

    def remaining(self, cap):
        remaining = self.deadline - time.time()
        if remaining <= 0:
            raise Failure('overall test deadline reached; restore must continue independently')
        return min(cap, remaining)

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

    def load_candidate(self):
        candidate_dir = Path(self.args.candidate_dir)
        self.candidate = read_json(candidate_dir / 'candidate.json')
        self.provenance = read_json(candidate_dir / 'provenance.json')
        self.expected = self.candidate['linux']['expect']
        if 'mcu' not in self.candidate:
            raise Failure('Nightly requires an explicitly selected MCU candidate')
        for name in ('candidate.json', 'provenance.json'):
            shutil.copyfile(candidate_dir / name, self.output / name)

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
                self.dut._shell.download(['sudo', '-n', 'tar', '-czf', '-', '-C', self.remote,
                                         '--exclude=tools', '--exclude=dut_runner.py', '.'],
                                         partial, 'collect', timeout=100)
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
