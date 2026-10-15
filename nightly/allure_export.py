#!/usr/bin/env python3
"""Export existing qualification artifacts to native Allure results, offline.

The exporter never executes tests or copies an artifact tree. It uses the HTML
report's bounded evidence reader and emits only normalized, sanitized records.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import urlsplit
import uuid
import xml.etree.ElementTree as ET

try:
    from . import report
except ImportError:
    import report


SCHEMA = 1
METRIC_KEYS = (
    'cpu.bogo_ops_per_second', 'cpu.peak_temperature_c', 'memory.duration_seconds',
    'ufs.write_mib_s', 'ufs.read_mib_s', 'ethernet.forward_mbit_s', 'ethernet.reverse_mbit_s',
    'diagnostics.i2c_recoveries', 'diagnostics.battery_errors', 'diagnostics.rx_drops',
    'diagnostics.tcp_retransmits_forward', 'diagnostics.tcp_retransmits_reverse',
)
PHASE_STAGE = {'cpu-stress': 'cpu', 'memory-integrity': 'memory',
               'ufs-file-integrity': 'storage', 'kernel-selftests': 'selftests',
               'smoke-and-tools': 'baseline', 'planned-reboot': 'final-check'}
PHASE_ATTACHMENTS = {
    'smoke-and-tools': ('baseline.json', 'baseline-dmesg.log'),
    'cpu-stress': ('cpu.json', 'cpu.log'),
    'memory-integrity': ('memory.json', 'memory.log', 'memory-stress.json', 'memory-stress.log'),
    'ufs-file-integrity': ('storage.json', 'storage-fio.json'),
    'kernel-selftests': ('selftests.json',),
    'planned-reboot': ('final-check.json', 'final-dmesg.log'),
}
ROOT_COMMAND_LOGS = {
    'install-candidate': ('prepare.log', 'upload.log'),
    'smoke-and-tools': ('mcu-identity.log', 'before-labgrid.log'),
    'ethernet-bidirectional': ('iperf-forward.log', 'iperf-reverse.log'),
    'post-stress-health': ('after-stress-labgrid.log',),
    'planned-reboot': ('request-reboot.log', 'after-reboot-labgrid.log'),
}
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
SECRET_KEY = re.compile(r'password|passwd|token|secret|credential|authorization|private.?key|access.?key', re.I)
MAX_OUTPUT = 96 * 1024 * 1024


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def milliseconds(value):
    if report.number(value):
        return round(value * 1000) if value >= 0 else None
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if moment.tzinfo is None:
                return None
            return round(moment.timestamp() * 1000)
        except (ValueError, OverflowError):
            return None
    return None


def safe_url(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme == 'https' and parsed.netloc and not parsed.username
                and not parsed.password and not parsed.query and not SECRET_KEY.search(parsed.fragment)):
            return value
    except ValueError:
        pass
    return None


def clean(value, evidence):
    if isinstance(value, dict):
        return {str(k): ('[redacted]' if SECRET_KEY.search(str(k)) else
                clean(report.failure_excerpt(v) if str(k) in ('error', 'trace') and isinstance(v, str) else v, evidence))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v, evidence) for v in value]
    if isinstance(value, str):
        value = ANSI.sub('', evidence.clean(value))
        value = re.sub(r'https?://[^\s<>"\x27]+',
                       lambda m: m[0] if safe_url(m[0]) else '[redacted URL]', value)
        return ''.join(c for c in value if ord(c) >= 32 or c in '\n\t')
    return value


def flag(argv, name):
    if not isinstance(argv, list):
        return None
    for index, value in enumerate(argv):
        if value == name and index + 1 < len(argv):
            return argv[index + 1]
        if isinstance(value, str) and value.startswith(name + '='):
            return value[len(name) + 1:]
    return None


def numeric_option(value, suffix=''):
    if report.number(value):
        return value
    if isinstance(value, str):
        match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)' + re.escape(suffix), value)
        if match:
            return float(match[1])
    return None


def profile_parameters(model):
    """Only measured/declared configuration participates; never current defaults."""
    declared = model['docs']['summary.json'].get('workload_parameters', {})
    allowed = {'cpu': ('seconds', 'workers', 'method', 'verify'),
               'memory': ('budget_seconds', 'vm_seconds', 'vm_workers', 'vm_total_mib',
                          'verify', 'memtester_mib', 'memtester_iterations'),
               'storage': ('budget_seconds', 'size_mib', 'verification'),
               'network': ('seconds_per_direction', 'directions')}
    parameters = {group: {key: declared.get(group, {}).get(key) for key in keys
                         if declared.get(group, {}).get(key) is not None}
                  for group, keys in allowed.items()}
    stages = model['stages']
    argv = stages['cpu'].get('argv', [])
    observed_cpu = numeric_option(flag(argv, '--timeout'), 's')
    if observed_cpu is not None:
        if parameters['cpu'].get('seconds', observed_cpu) != observed_cpu:
            raise report.ReportError('Declared and executed CPU profiles disagree')
        parameters['cpu'].setdefault('seconds', observed_cpu)
        parameters['cpu'].setdefault('workers', 'all' if flag(argv, '--cpu') == '0' else flag(argv, '--cpu'))
        parameters['cpu'].setdefault('method', flag(argv, '--cpu-method'))
        parameters['cpu'].setdefault('verify', '--verify' in argv)
    memory = stages['memory']
    argv = memory.get('argv', [])
    if len(argv) >= 3:
        parameters['memory'].setdefault('memtester_mib', numeric_option(argv[1], 'M'))
        parameters['memory'].setdefault('memtester_iterations', numeric_option(argv[2]))
    command = stages['storage'].get('command', {})
    size = numeric_option(flag(command.get('argv', []), '--size'))
    if size is not None:
        parameters['storage'].setdefault('size_mib', size / 1048576)
        parameters['storage'].setdefault('verification', 'crc32c-full-write-read'
                                         if flag(command.get('argv', []), '--verify') == 'crc32c' else 'unknown')
    forward = model['docs']['iperf-forward.json'].get('start', {}).get('test_start', {})
    if report.number(forward.get('duration')):
        parameters['network'].setdefault('seconds_per_direction', forward['duration'])
        parameters['network'].setdefault('directions', ['forward', 'reverse'])
    # Integer and float JSON representations must yield identical history IDs.
    def normalized(value):
        if isinstance(value, dict):
            return {k: normalized(v) for k, v in value.items() if v is not None}
        if isinstance(value, list):
            return [normalized(v) for v in value]
        return int(value) if isinstance(value, float) and value.is_integer() else value
    return normalized(parameters)


def status(value):
    return {'pass': 'passed', 'passed': 'passed', 'fail': 'failed', 'failed': 'failed',
            'skip': 'skipped', 'skipped': 'skipped'}.get(value, 'broken')


class Export:
    def __init__(self, results, *, profile_reference=None, run_id=None, run_url=None):
        self.evidence = report.Evidence(results)
        self.model = report.load_model(self.evidence)
        self.docs, self.stages = self.model['docs'], self.model['stages']
        self.summary = self.docs['summary.json']
        parameters = profile_parameters(self.model)
        self.profile_reference = None
        if profile_reference is not None:
            reference = report.load_model(report.Evidence(profile_reference))
            requested = profile_parameters(reference)
            for group, values in parameters.items():
                for key, value in values.items():
                    if key in requested[group] and requested[group][key] != value:
                        raise report.ReportError('Profile reference contradicts available workload evidence')
                requested[group].update(values)
            parameters = requested
            self.profile_reference = reference['docs']['summary.json'].get('github_run_id', 'unrecorded')
        self.profile_parameters = parameters
        seconds = parameters['cpu'].get('seconds')
        prefix = 'cpu' + str(int(seconds)) if report.number(seconds) else 'unknown'
        self.profile_id = prefix + '-' + digest(canonical(parameters))[:12]
        self.run_id = str(run_id or self.summary.get('github_run_id') or
                          self.docs['workflow-status.json'].get('run_id') or
                          self.docs['run-origin.json'].get('run_id') or 'unrecorded')
        self.run_url = safe_url(run_url or self.docs['workflow-status.json'].get('url') or
                                self.docs['run-origin.json'].get('url'))
        self.start = milliseconds(self.summary.get('started_at'))
        self.stop = milliseconds(self.summary.get('finished_at'))
        if self.start is None:
            self.start = milliseconds(self.docs['run-origin.json'].get('created_at'))
        self.files, self.results = {}, []
        self.missing = []
        self.metric_values = {}
        self.diagnostics = {}
        self.result_names = set()
        # Discover sensitive JSON fields before sanitizing any attachment.
        for name, data in self.evidence.dut.items():
            if name.endswith('.json'):
                self.evidence.parse_json(data)

    def put(self, filename, data):
        if filename in self.files:
            raise report.ReportError('Duplicate output file')
        if isinstance(data, str):
            data = data.encode()
        if len(data) > report.MAX_FILE or sum(map(len, self.files.values())) + len(data) > MAX_OUTPUT:
            raise report.ReportError('Export size limit exceeded')
        self.files[filename] = data

    def json_file(self, filename, value):
        self.put(filename, json.dumps(clean(value, self.evidence), ensure_ascii=False,
                                       indent=2, allow_nan=False) + '\n')

    def attachment(self, label, content, mime='application/json', extension='json'):
        if mime == 'application/json':
            text = json.dumps(clean(content, self.evidence), ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        elif mime == 'image/svg+xml':
            # Only generated SVG reaches this branch; graph() escapes every
            # evidence label. Rewriting its XML namespace would corrupt it.
            text = content
        else:
            text = clean(content, self.evidence)
        source = str(uuid.uuid4()) + '-attachment.' + extension
        self.put(source, text)
        return {'name': clean(label, self.evidence), 'source': source, 'type': mime}

    def dut_attachment(self, name):
        data = self.evidence.dut.get('results/' + name)
        if data is None:
            return None
        if name.endswith('.json'):
            return self.attachment(name, self.evidence.parse_json(data))
        return self.attachment(name, data.decode('utf-8', 'replace'), 'text/plain', 'txt')

    def result(self, identity, name, outcome, group, *, reason='', description='', start=None,
               stop=None, duration=None, attachments=(), extra_parameters=()):
        if identity in self.result_names:
            raise report.ReportError('Duplicate test identity')
        self.result_names.add(identity)
        full_name = 'flipperone.' + identity
        profile_identity = self.profile_id + '::' + full_name
        item = {'uuid': str(uuid.uuid4()), 'historyId': digest(profile_identity),
                'testCaseId': digest(profile_identity), 'fullName': full_name,
                'name': name, 'status': outcome, 'stage': 'finished',
                'description': description,
                'labels': [{'name': 'parentSuite', 'value': 'Flipper One Linux'},
                           {'name': 'suite', 'value': group},
                           {'name': 'subSuite', 'value': self.profile_id},
                           {'name': 'framework', 'value': 'fo-lab artifact import'},
                           {'name': 'language', 'value': 'python'},
                           {'name': 'workloadProfile', 'value': self.profile_id}],
                'parameters': [{'name': 'workload profile', 'value': self.profile_id},
                               {'name': 'run ID', 'value': self.run_id, 'excluded': True},
                               *extra_parameters],
                'attachments': [v for v in attachments if v]}
        if reason:
            item['statusDetails'] = {'message': report.failure_excerpt(reason)}
        if self.run_url:
            item['links'] = [{'name': 'GitHub Actions run', 'url': self.run_url, 'type': 'link'}]
        # Allure requires absolute bounds for timing. Missing bounds stay absent;
        # measured durations are retained as parameters rather than invented dates.
        if start is not None and stop is not None and stop >= start:
            item.update(start=start, stop=stop)
        elif duration is not None:
            item['parameters'].append({'name': 'recorded duration (s)', 'value': str(duration), 'excluded': True})
        item = clean(item, self.evidence)
        self.results.append(item)
        return item

    def phases(self):
        for phase_id, title, description, criterion in report.PHASES:
            phase = self.model['phases'].get(phase_id, {})
            source_status = phase.get('status', 'not-run')
            reason = phase.get('error', '')
            if not phase:
                reason = 'NOT RUN: mandatory phase has no recorded result.'
            elif source_status not in ('passed', 'failed', 'skipped') and not reason:
                reason = 'INCOMPLETE: phase did not record a terminal result.'
            attachments = [self.dut_attachment(n) for n in PHASE_ATTACHMENTS.get(phase_id, ())]
            stage = self.stages.get(PHASE_STAGE.get(phase_id), {})
            commands = []
            for command in (stage.get('vm_stress', {}), stage.get('command', {}), stage):
                if command.get('argv'):
                    commands.append(command['argv'])
            for filename in ROOT_COMMAND_LOGS.get(phase_id, ()):
                commands.extend(line[8:] for line in self.evidence.text(filename).splitlines()
                                if line.startswith('COMMAND '))
            if commands:
                attachments.append(self.attachment('Actual commands', commands))
            if phase_id == 'ethernet-bidirectional':
                attachments.extend(self.attachment(direction + ' iperf result', self.docs['iperf-' + direction + '.json'])
                                   for direction in ('forward', 'reverse') if self.docs['iperf-' + direction + '.json'])
            if phase_id == 'install-candidate':
                attachments.append(self.attachment('Selected candidate', self.docs['candidate.json']))
            self.result('phase.' + phase_id, title, status(source_status), 'Mandatory phases',
                        reason=reason, description=description + '\n\nPass criteria: ' + criterion,
                        duration=phase.get('seconds'), attachments=attachments)
        for phase_id, phase in self.model['phases'].items():
            if phase_id not in {p[0] for p in report.PHASES}:
                self.result('controller.' + str(phase_id), str(phase_id), status(phase.get('status')),
                            'Controller checks', reason=phase.get('error', ''), duration=phase.get('seconds'))

    def devices(self):
        for checkpoint in ('before', 'after-stress', 'after-reboot'):
            raw = self.evidence.read(checkpoint + '-devices.xml')
            if raw is None:
                self.result('devices.' + checkpoint + '.evidence', checkpoint + ': device evidence unavailable',
                            'broken', 'Device initialization', reason='NOT RUN: required device JUnit is unavailable.')
                continue
            report.junit(raw)  # Reject malformed XML and entities using the same reader policy.
            root = ET.fromstring(raw)
            cases = list(root.iter('testcase'))
            if len(cases) > 512:
                raise report.ReportError('Device case limit exceeded')
            for case in cases:
                name = case.get('name')
                if not name:
                    raise report.ReportError('Device case has no stable name')
                failure, error, skip = case.find('failure'), case.find('error'), case.find('skipped')
                outcome = 'failed' if failure is not None else 'broken' if error is not None else 'skipped' if skip is not None else 'passed'
                detail = failure if failure is not None else error if error is not None else skip
                reason = (detail.get('message', '') + '\n' + (detail.text or '')) if detail is not None else ''
                seconds = numeric_option(case.get('time'))
                self.result('devices.' + checkpoint + '.' + name, checkpoint + ': ' + name, outcome,
                            'Device initialization', reason=reason, duration=seconds,
                            description='Imported individual pytest JUnit case; this checks initialization, not full functional I/O.',
                            extra_parameters=[{'name': 'checkpoint', 'value': checkpoint}])
            if len(cases) < 21:
                self.result('devices.' + checkpoint + '.coverage', checkpoint + ': device coverage incomplete',
                            'broken', 'Device initialization', reason=f'INCOMPLETE: {len(cases)} of 21 required case results received.')

    def selftests(self):
        for test in self.stages['selftests'].get('tests', []):
            name = test.get('test')
            if name not in report.SELFTESTS:
                continue
            tap = test.get('tap', {})
            outcome = report.selftest_status(test)
            self.result('selftest.' + name, name, status(outcome), 'Kernel selftests',
                        reason=f'Exit {test.get("returncode")}; TAP cases={tap.get("cases", "unrecorded")}, '
                               f'failed={tap.get("failed", "unrecorded")}, skipped={tap.get("skipped", "unrecorded")}.',
                        description='Native selected kernel selftest. rseq basic_test uses assertions and emits no TAP plan.',
                        duration=test.get('duration_seconds'),
                        attachments=[self.attachment('Native result', test),
                                     self.dut_attachment('selftest-' + name.replace('/', '-') + '.log')])

    def metric(self, key, value, reason):
        if report.number(value):
            self.metric_values[key] = value
        else:
            self.missing.append({'key': key, 'reason': reason})

    def measurements(self):
        cpu_log = self.evidence.text('cpu.log', True)
        match = re.search(r'stress-ng: metrc:.*?\bcpu\s+(\d+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)', cpu_log)
        self.metric('cpu.bogo_ops_per_second', float(match[5]) if match else None, 'CPU metrics log unavailable or incomplete.')
        temps = [r['value'] / 1000 for r in self.model['telemetry']
                 if r['stage'] == 'cpu' and r['kind'] == 'temperature' and r['unit'] == 'mC']
        self.metric('cpu.peak_temperature_c', max(temps) if temps else None, 'CPU temperature samples unavailable.')
        self.metric('memory.duration_seconds', self.stages['memory'].get('duration_seconds'), 'RAM stage duration unavailable.')
        fio = self.evidence.json('storage-fio.json', True)
        jobs = fio.get('jobs', [])
        job = jobs[0] if jobs else self.stages['storage'].get('verification', {}).get('job', {})
        for direction in ('write', 'read'):
            value = job.get(direction, {}).get('bw_bytes')
            self.metric('ufs.' + direction + '_mib_s', value / 1048576 if report.number(value) else None,
                        'fio ' + direction + ' bandwidth unavailable.')
        for direction in ('forward', 'reverse'):
            end = self.docs['iperf-' + direction + '.json'].get('end', {})
            value = end.get('sum_received', {}).get('bits_per_second')
            self.metric('ethernet.' + direction + '_mbit_s', value / 1e6 if report.number(value) else None,
                        'Completed iperf ' + direction + ' result unavailable.')
            self.metric('diagnostics.tcp_retransmits_' + direction, end.get('sum_sent', {}).get('retransmits'),
                        'TCP retransmit count unavailable for ' + direction + '.')
        history_names = sorted(n for n in self.evidence.dut
                               if re.fullmatch(r'results/history/final-check-[0-9]+/new-dmesg.log', n))
        final = self.model['histories'][-1] if self.model['histories'] else self.stages['final-check']
        name = history_names[-1] if history_names else 'results/new-dmesg.log'
        data = self.evidence.dut.get(name)
        if data is not None and final.get('dmesg_scope') == 'since_baseline':
            text = data.decode('utf-8', 'replace')
            i2c = text.count('SDA held low')
            battery = sum(bool(re.search(r'bq27xxx-battery.*error reading|power_supply.*driver failed to report', line)) for line in text.splitlines())
            self.metric('diagnostics.i2c_recoveries', i2c, '')
            self.metric('diagnostics.battery_errors', battery, '')
            self.diagnostics.update(i2c_recoveries=i2c, battery_errors=battery,
                                    dmesg_scope='post-stress delta since baseline')
            self.delta_attachment = self.attachment('Post-stress kernel log delta', text, 'text/plain', 'txt')
        else:
            self.delta_attachment = None
            for key in ('diagnostics.i2c_recoveries', 'diagnostics.battery_errors'):
                self.metric(key, None, 'A post-stress dmesg delta with since_baseline scope is unavailable.')
        counters = final.get('network_counters', {}).get('delta')
        drops = [v['rx_dropped'] for v in counters.values() if isinstance(v, dict) and report.number(v.get('rx_dropped'))] if isinstance(counters, dict) else []
        self.metric('diagnostics.rx_drops', sum(drops) if drops else None, 'Post-stress RX-drop counter delta unavailable.')
        self.diagnostics['critical_console_faults'] = len(self.model['faults']) if self.docs['probe-evidence.json'] else None

    def verdict(self):
        controller = self.summary.get('status', 'incomplete')
        evidence_status = self.model['status']
        diagnostics = [f'Controller verdict: {controller}. Evidence verdict: {evidence_status}.',
                       'Diagnostic warning counts do not change the original failure criteria.',
                       'Restoration and publication are separate outcomes; this pilot does not replace the primary report.']
        for key, value in self.diagnostics.items():
            diagnostics.append(key + ': ' + str(value))
        if self.model['faults']:
            diagnostics.extend('CRITICAL: ' + str(f.get('text', 'console fault')) for f in self.model['faults'])
        if self.missing:
            diagnostics.append('INCOMPLETE measurements: ' + ', '.join(m['key'] for m in self.missing))
        attachments = self.diagnostic_attachments()
        self.result('qualification.verdict', 'Qualification verdict and diagnostic findings', status(evidence_status),
                    'Controller checks', reason='\n'.join(diagnostics), description='\n\n'.join(diagnostics),
                    start=self.start, stop=self.stop, attachments=attachments)

    def diagnostic_attachments(self):
        attachments = [self.attachment('Diagnostic findings and missing measurements',
                                      {'diagnostics': self.diagnostics, 'missing_measurements': self.missing}),
                       self.attachment('Qualification summary', self.summary),
                       self.attachment('Build provenance', self.docs['provenance.json']),
                       self.delta_attachment]
        if self.model['faults']:
            attachments.append(self.attachment('Critical console fault events', [
                {key: event.get(key) for key in ('at', 'event', 'text', 'source_file') if key in event}
                for event in self.model['faults']]))
        rows = self.model['telemetry']
        if rows:
            table = io.StringIO()
            writer = csv.DictWriter(table, fieldnames=('timestamp_utc', 'stage', 'kind', 'sensor', 'value', 'unit'))
            writer.writeheader()
            writer.writerows({key: row[key] for key in writer.fieldnames} for row in rows)
            attachments.append(self.attachment('Temperature and CPU frequency samples', table.getvalue(), 'text/csv', 'csv'))
            svg = report.graph(rows, lambda value: html.escape(clean(str(value), self.evidence), quote=True)).split('</svg>', 1)[0] + '</svg>'
            if svg.startswith('<svg'):
                svg = svg.replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
                svg = svg.replace('<title>', '<style>text{font:11px sans-serif;fill:#526873}.grid{stroke:#dce4e5}</style><title>', 1)
                attachments.append(self.attachment('Temperature over time', svg, 'image/svg+xml', 'svg'))
        return attachments

    def build(self):
        self.phases()
        self.devices()
        self.selftests()
        self.measurements()
        metrics = []
        for key in METRIC_KEYS:
            if key not in self.metric_values:
                continue
            if self.start is None or self.stop is None or self.stop < self.start:
                self.missing.append({'key': key, 'reason': 'Native performance sample needs recorded start/stop timestamps.'})
                continue
            scoped = self.profile_id + '.' + key
            metrics.append({'id': scoped, 'key': scoped, 'value': self.metric_values[key],
                            'start': self.start, 'stop': self.stop})
        self.verdict()
        for item in self.results:
            self.json_file(item['uuid'] + '-result.json', item)
        self.json_file('run-metrics-perf.json', metrics)
        expected = self.docs['candidate.json'].get('linux', {}).get('expect', {})
        counts = {'results': len(self.results), 'statuses': dict(Counter(r['status'] for r in self.results)),
                  'mandatory_phases': len(report.PHASES),
                  'observed_device_cases': sum(v['cases'] for v in self.model['devices'].values()),
                  'expected_device_cases': 63, 'observed_selftests': len(self.stages['selftests'].get('tests', [])),
                  'expected_selftests': 4, 'performance_samples': len(metrics)}
        audit = {'schema': SCHEMA, 'profile_id': self.profile_id, 'profile_parameters': self.profile_parameters,
                 'profile_reference_run_id': self.profile_reference,
                 'report_name': 'Flipper One · ' + self.profile_id.split('-')[0] + ' · run ' + self.run_id,
                 'run': {'id': self.run_id, 'url': self.run_url, 'started_at': self.start, 'finished_at': self.stop},
                 'environment': {'rootfs': expected.get('BUILD_ID', 'unrecorded'),
                                 'kernel': expected.get('kernel', 'unrecorded'),
                                 'os_profile': expected.get('profile', 'unrecorded'),
                                 'workload_profile': self.profile_id},
                 'controller_status': self.summary.get('status', 'incomplete'),
                 'evidence_status': self.model['status'], 'counts': counts,
                 'metric_keys': {k: self.profile_id + '.' + k for k in METRIC_KEYS},
                 'metrics': metrics, 'incomplete_measurements': self.missing,
                 'diagnostics': self.diagnostics,
                 'limitations': ['Artifact import only; no tests executed.',
                                 'Device cases import JUnit; missing files produce explicit broken evidence records.',
                                 'Phase boundaries are not recorded by the controller; durations are parameters, not invented timestamps.',
                                 'Profile reference fills unavailable requested configuration only, never test results.',
                                 'Warning metrics are diagnostic, without retrospective failure thresholds.',
                                 'Only allowlisted normalized records, cleaned logs and generated telemetry are exported.']}
        self.json_file('export-audit.json', audit)
        return clean(audit, self.evidence)


def export(results, output, **options):
    destination = Path(output)
    if destination.is_symlink():
        raise report.ReportError('Output symlinks are not permitted')
    # Resolve caller-selected parent aliases (including macOS /var and /tmp).
    # Artifact-derived names never participate in output paths.
    destination = destination.resolve()
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise report.ReportError('Output must be absent or an empty directory')
    root = Path(results).resolve()
    resolved = destination.resolve()
    if resolved == root or root in resolved.parents:
        raise report.ReportError('Output must be outside the input artifact')
    exporter = Export(results, **options)
    audit = exporter.build()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.allure-export-', dir=destination.parent))
    try:
        for name, data in exporter.files.items():
            (temporary / name).write_bytes(data)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return audit


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--profile-reference', type=Path)
    parser.add_argument('--run-id')
    parser.add_argument('--run-url')
    args = parser.parse_args(argv)
    try:
        audit = export(args.results, args.output, profile_reference=args.profile_reference,
                       run_id=args.run_id, run_url=args.run_url)
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError) as error:
        print('Allure export failed: ' + (str(error) if isinstance(error, report.ReportError) else type(error).__name__))
        return 1
    print(f'Exported {audit["counts"]["results"]} results and {audit["counts"]["performance_samples"]} performance samples: {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
