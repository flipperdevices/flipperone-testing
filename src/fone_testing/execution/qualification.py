"""Lifecycle and evidence completion for system qualification profiles."""
import contextlib
import os
from pathlib import Path
import shutil
import time
import xml.etree.ElementTree as ET

from fone_testing.agents.linux.workloads import STORAGE_REFERENCE
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.artifacts import read_json, write_json
from fone_testing.runtime.errors import Failure
from fone_testing.infrastructure.lab.lease import lease_passwords, read_lease
from fone_testing.reporting.evidence.probe import export_probe_events
from fone_testing.reporting.evidence.redaction import scrub_json
from fone_testing.reporting.evidence.sanitize import sanitize_artifact
from fone_testing.execution.profiles import (
    CPU_ADMISSION_SECONDS, MCU_PROFILES, REPORT_SUITES, REQUIRED_PHASES,
    WORKLOAD_PARAMETERS, WORKLOAD_PROFILE, expected_profile_counts,
)


def complete(results, phases=REQUIRED_PHASES):
    return ([item['name'] for item in results] == list(phases)
            and all(item['status'] == 'passed' for item in results))


class Suite(RunContext):
    def __init__(self, args):
        super().__init__(args)
        self.profile = getattr(args, 'profile', 'qualification')
        self.expected_counts = expected_profile_counts(self.profile)
        self.results = []
        self.finalized = False

    def complete(self):
        return complete(self.results, self.expected_counts)

    def save_summary(self):
        status = ('passed' if self.complete() else 'failed' if self.finalized
                  or any(r['status'] == 'failed' for r in self.results) else 'running')
        data = {'schema': 1, 'started_at': self.started,
                'finished_at': time.time() if self.finalized else None, 'updated_at': time.time(),
                'run_id': self.run_id, 'remote_directory': self.remote,
                'github_run_id': os.getenv('GITHUB_RUN_ID'),
                'profile': self.profile, 'budgets': {'controller_seconds': self.args.timeout_seconds},
                'status': status,
                'restoration': 'pending-external-observer', 'phases': self.results}
        if self.profile not in MCU_PROFILES:
            data.update(workload_profile=WORKLOAD_PROFILE, workload_parameters=WORKLOAD_PARAMETERS)
            data['budgets']['required_remaining_before_cpu_seconds'] = CPU_ADMISSION_SECONDS
        write_json(self.output / 'summary.json', data)
        root = ET.Element('testsuite', name=REPORT_SUITES[self.profile], tests=str(len(self.results)),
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
        if 'linux' in self.candidate:
            self.expected = self.candidate['linux']['expect']
        elif self.profile in MCU_PROFILES and 'mcu_pr' in self.provenance:
            # An MCU PR build runs against the Linux the stand already has;
            # installation reads that identity before the MCU write.
            self.expected = None
        else:
            raise Failure('Qualification requires an explicitly pinned Linux candidate')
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
                    write_json(path, scrub_json(read_json(path), self.secrets))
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
                self.shell.download(['sudo', '-n', 'tar', '-czf', '-', '-C', self.remote,
                                         '--exclude=tools', '--exclude=dut_runner.py',
                                         '--exclude=./results/' + STORAGE_REFERENCE, '.'],
                                         partial, 'collect', timeout=100)
                partial.replace(destination)
        except Exception as error:
            self.results.append({'name': 'evidence', 'status': 'failed', 'seconds': 0,
                                 'error': str(error)})
        finally:
            partial.unlink(missing_ok=True)
        if self.network and getattr(self, 'storage_reference_requested', False):
            try:
                self.shell.run(['sudo', '-n', 'rm', '-f', '--', self.remote + '/results/' + STORAGE_REFERENCE],
                               'clean-storage-reference', timeout=30)
            except Failure as error:
                self.results.append({'name': 'storage-cleanup', 'status': 'failed', 'seconds': 0,
                                     'error': str(error)})
        log_dir = os.getenv('FO_LOG_DIR')
        try:
            if not log_dir:
                raise Failure('FO_LOG_DIR is required to verify console fault coverage')
            lease = read_lease()
            if not isinstance(lease, dict) or not isinstance(lease.get('duts'), list):
                raise Failure('Invalid lease contract for console fault coverage')
            for password in lease_passwords(lease):
                if password not in self.secrets:
                    self.secrets.append(password)
            exported = export_probe_events(log_dir, self.output / 'debug-probe-events',
                                           self.secrets, lease=lease)
            from fone_testing.reporting.evidence.archive import transcripts
            from fone_testing.reporting.evidence.sanitize import Sanitizer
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
