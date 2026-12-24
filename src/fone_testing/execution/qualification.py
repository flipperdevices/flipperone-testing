"""Lifecycle and evidence completion for system qualification profiles."""
import contextlib
from copy import deepcopy
import os
from pathlib import Path
import shutil
import time
import xml.etree.ElementTree as ET

from fone_testing.runtime.context import RunContext
from fone_testing.runtime.artifacts import read_json, write_json
from fone_testing.runtime.errors import Failure
from fone_testing.reporting.evidence.redaction import scrub_json
from fone_testing.reporting.evidence.sanitize import sanitize_artifact
from fone_testing.execution.profiles import MCU_PROFILES, REPORT_SUITES


class Suite(RunContext):
    def __init__(self, args, *, plan=None, admission_budgets=None,
                 workload_parameters: dict | None = None, workload_profile: str = 'default'):
        super().__init__(args)
        self.profile = getattr(args, 'profile', 'qualification')
        self.plan = plan or {}
        self.admission_budgets = dict(admission_budgets or {})
        self.workload_parameters = deepcopy(workload_parameters)
        self.workload_profile = workload_profile
        self.results = []
        self.finalized = False
        self.handover_ready = False

    def complete(self):
        return (bool(self.plan) and [item['name'] for item in self.results] == list(self.plan)
                and all(item['status'] == 'passed' for item in self.results))

    def save_summary(self):
        status = ('passed' if self.complete() else 'failed' if self.finalized
                  or any(r['status'] == 'failed' for r in self.results) else 'running')
        data = {'schema': 1, 'started_at': self.resources.started,
                'finished_at': time.time() if self.finalized else None, 'updated_at': time.time(),
                'run_id': self.resources.run_id, 'remote_directory': self.resources.remote,
                'github_run_id': os.getenv('GITHUB_RUN_ID'),
                'profile': self.profile, 'budgets': {'controller_seconds': self.args.timeout_seconds},
                'status': status, 'handover_ready': self.handover_ready,
                'restoration': 'pending-external-observer', 'phases': self.results}
        data['budgets']['minimum_remaining_seconds_by_phase'] = self.admission_budgets
        if self.workload_parameters is not None:
            data.update(workload_profile=self.workload_profile, workload_parameters=self.workload_parameters)
        write_json(self.resources.output / 'summary.json', data)
        root = ET.Element('testsuite', name=REPORT_SUITES[self.profile], tests=str(len(self.results)),
                          failures=str(sum(r['status'] != 'passed' for r in self.results)))
        for result in self.results:
            case = ET.SubElement(root, 'testcase', classname='nightly', name=result['name'],
                                 time=str(result['seconds']))
            if result['status'] != 'passed':
                ET.SubElement(case, 'failure', message=result['error']).text = result['error']
        ET.ElementTree(root).write(self.resources.output / 'nightly.xml', encoding='utf-8', xml_declaration=True)

    @contextlib.contextmanager
    def phase(self, name):
        self.resources.current_phase = name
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
            shutil.copyfile(candidate_dir / name, self.resources.output / name)

    def collect(self):
        # Evidence has its own bounded grace period; hardware recovery is owned by fo-lab.
        self.finalized = True
        self.resources.deadline = max(self.resources.deadline, time.time() + 180)
        for name in ('initial.json', 'prepared.json'):
            path = self.resources.output / name
            if path.exists():
                try:
                    write_json(path, scrub_json(read_json(path), self.resources.secrets))
                except (OSError, ValueError):
                    # Interrupted fo prepare can leave partial JSON. Do not
                    # retain an unsanitizable fragment or lose console evidence.
                    path.unlink(missing_ok=True)
                    self.results.append({'name': 'preparation-evidence', 'status': 'failed',
                                         'seconds': 0, 'error': f'Incomplete preparation evidence: {name}'})
        destination = self.resources.output / 'dut-evidence.tar.gz'
        partial = self.resources.output / 'dut-evidence.tar.gz.partial'
        try:
            # A reused output directory must not expose an earlier run's archive.
            destination.unlink(missing_ok=True)
            partial.unlink(missing_ok=True)
            if self.resources.network and self.resources.remote_created:
                self.resources.shell.download(['sudo', '-n', 'tar', '-czf', '-', '-C', self.resources.remote,
                                         *('--exclude=./' + name for name in sorted(self.resources.remote_evidence_excludes)), '.'],
                                         partial, 'collect', timeout=100, purpose='diagnostic')
                partial.replace(destination)
        except Exception as error:
            self.results.append({'name': 'evidence', 'status': 'failed', 'seconds': 0,
                                 'error': str(error)})
        finally:
            partial.unlink(missing_ok=True)
        try:
            self.lab.console_evidence()
        except (OSError, ValueError, Failure) as error:
            self.results.append({'name': 'probe-evidence', 'status': 'failed', 'seconds': 0,
                                 'error': str(error)})
        self.resources.known_hosts.unlink(missing_ok=True)
        self.save_summary()
        # SSH banners and exception context may repeat a console password.
        # The DUT tar contains only locally produced workload diagnostics.
        for path in self.resources.output.rglob('*'):
            if path.is_file() and path.suffix in ('.log', '.txt', '.json', '.jsonl', '.xml'):
                sanitize_artifact(path, self.resources.secrets)
