"""Extract measured metrics and diagnostic attachments; never emit test results."""
from __future__ import annotations

import csv
from datetime import datetime
import io
import json
import re
from urllib.parse import urlsplit
import uuid

from fone_testing.reporting.evidence.redaction import REDACTED, is_sensitive_key
from fone_testing.runtime.workload import normalized_parameters, workload_profile_id
from . import inputs
from .charts import temperature_svg
from .metric_definitions import METRICS


METRIC_KEYS = tuple(METRICS)


ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


MAX_OUTPUT = 96 * 1024 * 1024


def milliseconds(value):
    if inputs.number(value):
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
                and not parsed.password and not parsed.query and not is_sensitive_key(parsed.fragment)):
            return value
    except ValueError:
        pass
    return None


def clean(value, evidence):
    if isinstance(value, dict):
        return {str(k): (REDACTED if is_sensitive_key(k) else
                clean(inputs.failure_excerpt(v) if str(k) in ('error', 'trace') and isinstance(v, str) else v, evidence))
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
    if inputs.number(value):
        return value
    if isinstance(value, str):
        match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)' + re.escape(suffix), value)
        if match:
            return float(match[1])
    return None


def profile_parameters(model):
    """Use recorded configuration and reject contradictions in its declaration."""
    declared = model['docs']['summary.json'].get('workload_parameters', {})
    allowed = {'cpu': ('seconds', 'workers', 'method', 'verify'),
               'memory': ('budget_seconds', 'vm_seconds', 'vm_workers', 'vm_total_mib',
                          'verify', 'memtester_mib', 'memtester_iterations'),
               'storage': ('budget_seconds', 'size_mib', 'verification'),
               'network': ('seconds_per_direction', 'streams', 'directions')}
    parameters = {group: {key: declared.get(group, {}).get(key) for key in keys
                         if declared.get(group, {}).get(key) is not None}
                  for group, keys in allowed.items()}

    def observed(group, name, value):
        if value is None:
            return
        declared_value = parameters[group].get(name)
        if declared_value is not None and declared_value != value:
            raise inputs.EvidenceError(
                f'Declared and executed {group}.{name} disagree: {declared_value!r} != {value!r}')
        parameters[group][name] = value

    stages = model['stages']
    argv = stages['cpu'].get('argv', [])
    observed_cpu = numeric_option(flag(argv, '--timeout'), 's')
    if observed_cpu is not None:
        observed('cpu', 'seconds', observed_cpu)
        workers = flag(argv, '--cpu')
        observed('cpu', 'workers', 'all' if workers == '0' else numeric_option(workers))
        observed('cpu', 'method', flag(argv, '--cpu-method'))
        observed('cpu', 'verify', '--verify' in argv)
    memory = stages['memory']
    argv = memory.get('argv', [])
    if len(argv) >= 3:
        observed('memory', 'memtester_mib', numeric_option(argv[1], 'M'))
        observed('memory', 'memtester_iterations', numeric_option(argv[2]))
    observed('memory', 'budget_seconds', memory.get('budget_seconds'))
    stress = memory.get('vm_stress') or stages.get('memory-stress', {})
    argv = stress.get('argv', [])
    if argv:
        observed('memory', 'vm_seconds', numeric_option(flag(argv, '--timeout'), 's'))
        observed('memory', 'vm_workers', numeric_option(flag(argv, '--vm')))
        observed('memory', 'vm_total_mib', numeric_option(flag(argv, '--vm-bytes'), 'M'))
        observed('memory', 'verify', '--verify' in argv)
    storage = stages['storage']
    observed('storage', 'budget_seconds', storage.get('budget_seconds'))
    command = storage.get('command', {})
    size = numeric_option(flag(command.get('argv', []), '--size'))
    if size is not None:
        observed('storage', 'size_mib', size / 1048576)
        observed('storage', 'verification', 'crc32c-full-write-read'
                 if flag(command.get('argv', []), '--verify') == 'crc32c' else 'unknown')
    directions = []
    for direction in ('forward', 'reverse'):
        transfer = model['docs']['iperf-' + direction + '.json'].get('start', {}).get('test_start', {})
        observed('network', 'streams', numeric_option(transfer.get('num_streams')))
        if inputs.number(transfer.get('duration')):
            observed('network', 'seconds_per_direction', transfer['duration'])
            directions.append(direction)
    if directions:
        planned_directions = parameters['network'].get('directions', [])
        if planned_directions and any(direction not in planned_directions for direction in directions):
            raise inputs.EvidenceError('Executed network directions disagree with the declaration')
        parameters['network'].setdefault('directions', directions)
    # Integer and float JSON representations must yield identical history IDs.
    return normalized_parameters(parameters)


class Measurements:
    def __init__(self, results):
        self.evidence = inputs.Evidence(results)
        self.model = inputs.measurement_inputs(self.evidence)
        self.docs, self.stages = self.model['docs'], self.model['stages']
        self.summary = self.docs['summary.json']
        parameters = profile_parameters(self.model)
        self.profile_parameters = parameters
        self.profile_id = workload_profile_id(parameters)
        self.start = milliseconds(self.summary.get('started_at'))
        self.stop = milliseconds(self.summary.get('finished_at'))
        if self.start is None:
            self.start = milliseconds(self.docs['run-origin.json'].get('created_at'))
        self.files, self.missing, self.metric_values, self.diagnostics = {}, [], {}, {}
        for name, data in self.evidence.dut.items():
            if name.endswith('.json'):
                self.evidence.parse_json(data)


    def put(self, filename, data):
        if filename in self.files:
            raise inputs.EvidenceError('Duplicate output file')
        if isinstance(data, str):
            data = data.encode()
        if len(data) > inputs.MAX_FILE or sum(map(len, self.files.values())) + len(data) > MAX_OUTPUT:
            raise inputs.EvidenceError('Export size limit exceeded')
        self.files[filename] = data

    def attachment(self, label, content, mime='application/json', extension='json'):
        if mime == 'application/json':
            text = json.dumps(clean(content, self.evidence), ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        elif mime == 'image/svg+xml':
            # Only the generated temperature SVG reaches this branch; evidence
            # text is not interpolated into its markup. Preserve its namespace.
            text = content
        else:
            text = clean(content, self.evidence)
        source = str(uuid.uuid4()) + '-attachment.' + extension
        self.put(source, text)
        return {'name': clean(label, self.evidence), 'source': source, 'type': mime}

    def metric(self, key, value, reason):
        if inputs.number(value):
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
            self.metric('ufs.' + direction + '_mib_s', value / 1048576 if inputs.number(value) else None,
                        'fio ' + direction + ' bandwidth unavailable.')
        for direction in ('forward', 'reverse'):
            end = self.docs['iperf-' + direction + '.json'].get('end', {})
            value = end.get('sum_received', {}).get('bits_per_second')
            self.metric('ethernet.' + direction + '_mbit_s', value / 1e6 if inputs.number(value) else None,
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
        drops = [v['rx_dropped'] for v in counters.values() if isinstance(v, dict) and inputs.number(v.get('rx_dropped'))] if isinstance(counters, dict) else []
        self.metric('diagnostics.rx_drops', sum(drops) if drops else None, 'Post-stress RX-drop counter delta unavailable.')
        self.diagnostics['critical_console_faults'] = len(self.model['faults']) if self.docs['probe-evidence.json'] else None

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
            svg = temperature_svg(rows)
            if svg.startswith('<svg'):
                svg = svg.replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
                svg = svg.replace('<title>', '<style>text{font:11px sans-serif;fill:#526873}.grid{stroke:#dce4e5}</style><title>', 1)
                attachments.append(self.attachment('Temperature over time', svg, 'image/svg+xml', 'svg'))
        return attachments
