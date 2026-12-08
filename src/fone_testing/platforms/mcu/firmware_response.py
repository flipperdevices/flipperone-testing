"""firmware observations from the MCU diagnostic protocol."""
import re
from fone_testing.platforms.mcu.parsers import clean, properties, require


def identity(text):
    return properties(text)


def unit_tests(text):
    text = clean(text)
    statuses = re.findall(r'^Status: (PASSED|FAILED)\s*$', text, re.M)
    require(len(statuses) == 1, 'MCU unit_tests completion status missing')
    cases = re.findall(r'^[.]*([a-z_][a-z0-9_]*)\([^\n]*\)\s*$', text, re.M)
    require(len(cases) == len(set(cases)), 'Repeated MCU unit-test case')
    consumed = re.findall(r'Consumed: (\d+) ms', text)
    require(len(consumed) == 1, 'MCU unit_tests completion timing missing')
    return {'status': statuses[0].lower(), 'executed_cases': cases, 'duration_ms': int(consumed[0]),
            'failures': re.findall(r'^.*(?:FAILED\b|Leaked:|failed:|expected but was).*$', text, re.M)}


LOG_LINE = re.compile(r'^\d+ \[([EWIDT])\]\[([^\]]*)\] (.*)$', re.M)
I2C_ROW = re.compile(r'^([0-7])0 \| ((?:[@.]  ){15}[@.])$', re.M)
APP = re.compile(r'^\t(.+) \(([a-z0-9_]+)\)$', re.M)


def log(text):
    # dmesg replays the furi log ring buffer: "<tick> [<level>][<tag>] <message>".
    text = clean(text)
    entries = LOG_LINE.findall(text)
    if not entries:
        require(all(line.strip() in ('', 'dmesg', 'control>:') for line in text.splitlines()),
                'Malformed MCU log response')
    levels = {level: sum(entry[0] == level for entry in entries) for level in 'EWIDT'}
    lines = {level: [f'[{tag}] {message}' for found, tag, message in entries if found == level][-50:]
             for level in 'EW'}
    return {'levels': levels, 'errors': lines['E'], 'warnings': lines['W']}


def i2c_devices(text, bus):
    text = clean(text)
    require(re.search(rf'^Scanning {re.escape(bus)} bus \(', text, re.M) is not None, 'MCU I2C scan header missing')
    rows = I2C_ROW.findall(text)
    require([int(row) for row, _ in rows] == list(range(8)), 'Incomplete MCU I2C scan')
    return sorted(f'0x{int(row) * 16 + index:02x}' for row, cells in rows
                  for index, cell in enumerate(cells.split('  ')) if cell == '@')


def apps(text):
    text = clean(text)
    headers = list(re.finditer(r'^Available apps:$', text, re.M))
    require(len(headers) == 1, 'MCU application list header missing or ambiguous')
    rows = [line for line in text[headers[0].end():].splitlines() if line.strip() not in ('', 'control>:')]
    require(all(APP.fullmatch(line) for line in rows), 'Malformed MCU application row')
    found = APP.findall(text[headers[0].end():])
    require(len({appid for _, appid in found}) == len(found), 'Ambiguous MCU application list')
    return {appid: name for name, appid in found}


def verdict(text):
    # Test commands end with the CLI status line from lib/cli/cli_status.h.
    statuses = re.findall(r'^RET: (\d+)$', clean(text), re.M)
    require(len(statuses) == 1, 'MCU command verdict missing')
    return {'status': int(statuses[0])}
