"""Compact crash presentation; the complete capture stays in the evidence ZIP."""
from pathlib import Path
import re

from fone_testing.reporting.evidence.files import read_json


def fault_key(fault):
    return fault.get('event_id') or (fault.get('session'), fault.get('channel'),
                                     fault.get('at'), fault.get('text'))


def crash_stack(crash):
    if crash.get('symbols_verified_in_memory') is not True:
        return 'Decoded stack unavailable; see artifacts for collection details.'
    output = crash.get('registers_and_stacks', '')
    active = re.search(r'(?m)^\s*\*\s*(\d+)\s+Thread\b', output)
    frames = ''
    if active:
        block = re.search(r'(?ms)^Thread ' + active[1] + r' \([^\n]*\):\n(.*?)(?=^Thread \d+ |\Z)', output)
        if block:
            frames = '\n'.join(line for line in block[1].splitlines() if line.startswith('#'))
    text = frames or crash.get('decoded_exception', '').strip()
    pc = re.findall(r'\bpc=(0x[0-9a-f]{8})\b', crash.get('exception_log', ''), re.IGNORECASE)
    if frames and pc:
        text = f'Fault PC: {pc[-1]}\n\n' + text
    # Keep source filenames and line numbers; worker installation paths belong
    # to the downloadable capture, not the human-readable stack.
    text = re.sub(r'( at |^)(?:[A-Za-z]:)?/[^\n]*?/([^/\n]+:\d+[^\n]*)', r'\1\2', text, flags=re.MULTILINE)
    if len(text) > 16000:
        text = text[:16000] + '\nFull stack is available in artifacts.'
    return text or 'Decoded stack unavailable; see artifacts for collection details.'


def _case_crashes(native, records):
    # The guard attaches one incident after fixture teardown. It can still
    # identify the failing test when the host could not collect a backtrace.
    cases = {}
    for record in records:
        attachments = {a['name']: a['source'] for a in record.get('attachments') or []
                       if a.get('name') in ('MCU crash', 'MCU crash recovery') and a.get('type') == 'application/json'}
        if 'MCU crash' not in attachments:
            continue
        marker = read_json(native / attachments['MCU crash'])
        fault = marker.get('fault') if isinstance(marker, dict) else None
        if not isinstance(fault, dict) or not isinstance(fault.get('session'), str):
            continue
        if not all(isinstance(fault.get(k, ''), str) for k in ('event_id', 'at', 'channel', 'text')):
            continue
        case = {'test': record.get('name'), 'fault': fault}
        if 'MCU crash recovery' in attachments:
            recovery = read_json(native / attachments['MCU crash recovery'])
            if isinstance(recovery, dict) and recovery.get('event_id', fault.get('event_id')) == fault.get('event_id'):
                case['recovered'] = recovery.get('ok')
        cases.setdefault((fault['session'], fault_key(fault)), case)
    return cases


def _summary(crash, version, case, sanitizer):
    fault = case.get('fault') or crash.get('fault', {})
    kind = re.search(r'(HardFault|BusFault|MemManage|UsageFault)[:!]', str(fault.get('text', '')))
    return sanitizer.clean_json({'version': version, 'stack': crash_stack(crash),
                                 'kind': kind[1] if kind else 'MCU crash',
                                 'test': case.get('test'), 'recovered': case.get('recovered')})


def crash_summaries(results, sources, sanitizer, native, records):
    cases = _case_crashes(native, records)
    summaries, seen = [], set()
    for root in sorted({Path(results), *(source.parent for source in sources)}):
        snapshot = root / 'probe-evidence.json'
        directory = root
        if snapshot.exists():
            relative = Path(read_json(snapshot).get('source_directory', '.'))
            if relative.is_absolute() or relative.drive or '..' in relative.parts:
                raise ValueError('Invalid crash evidence directory')
            directory /= relative
        captures = directory / 'diagnostics' / 'mcu-crashes'
        if not captures.exists():
            continue
        observed = []
        for name in ('prepared.json', 'initial.json'):
            path = root / name
            if path.exists():
                observed.append(read_json(path).get('report', {}).get('versions', {}).get('mcu', {}))
        for path in sorted(captures.glob('*.json')):
            value = read_json(path)
            report = value.get('report', value)
            for crash in report.get('crashes', []):
                identity = crash.get('session'), fault_key(crash.get('fault', {}))
                if identity in seen:
                    continue
                seen.add(identity)
                firmware = crash.get('firmware', {})
                revision = crash.get('symbols', {}).get('revision', '')
                if not firmware:
                    firmware = next((v for v in observed if v.get('rp2350_firmware_commit')
                                     and revision.startswith(v['rp2350_firmware_commit'])), {})
                version = firmware.get('rp2350_firmware_version') or firmware.get('rp2350_firmware_commit') or 'Unknown'
                summaries.append(_summary(crash, version, cases.pop(identity, {}), sanitizer))
    for case in cases.values():
        summaries.append(_summary({}, 'Unknown', case, sanitizer))
    return summaries
