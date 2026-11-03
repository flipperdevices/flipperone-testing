"""firmware observations from the MCU diagnostic protocol."""
import re
from fone_testing.platforms.mcu.parsers import clean, properties, require


def identity(text, expected, uid):
    value = properties(text)
    require(bool(re.fullmatch(r'[0-9a-f]{7,40}', str(value.get('rp2350_firmware_commit'))))
            and value.get('rp2350_firmware_commit_dirty') == 'false'
            and value.get('rp2350_firmware_target') == '2',
            'MCU identity is incomplete or not a clean target-2 build')
    require(all(value.get(k) == v for k, v in expected.items()), 'MCU candidate identity mismatch')
    require(bool(re.fullmatch(r'[0-9a-f]{16}', str(uid))) and value.get('rp2350_hardware_uid') == uid,
            'MCU hardware UID changed')
    return value


def unit_tests(text):
    text = clean(text)
    statuses = re.findall(r'^Status: (PASSED|FAILED)\s*$', text, re.M)
    require(statuses == ['PASSED'], 'MCU unit_tests did not explicitly pass')
    require(not re.search(r'\b(?:FAILED\b|Leaked:|failed:|expected but was)', text),
            'MCU unit_tests reported a failure')
    cases = re.findall(r'^[.]*([a-z_][a-z0-9_]*)\([^\n]*\)\s*$', text, re.M)
    require(len(cases) == len(set(cases)), 'Repeated MCU unit-test case')
    for prefix in ('test_test_', 'cb_', 'nvm_', 'clay_'):
        require(any(v.startswith(prefix) for v in cases), 'Incomplete MCU unit-test group: ' + prefix)
    consumed = re.findall(r'Consumed: (\d+) ms', text)
    require(len(consumed) == 1, 'MCU unit_tests completion timing missing')
    return {'status': 'passed', 'executed_cases': cases, 'duration_ms': int(consumed[0])}


LOG_LINE = re.compile(r'^\d+ \[([EWIDT])\]\[([^\]]*)\] (.*)$', re.M)
I2C_ROW = re.compile(r'^([0-7])0 \| ((?:[@.]  ){15}[@.])$', re.M)
APP = re.compile(r'^\t(.+) \(([a-z0-9_]+)\)$', re.M)


def log(text):
    # dmesg replays the furi log ring buffer: "<tick> [<level>][<tag>] <message>".
    entries = LOG_LINE.findall(clean(text))
    require(entries, 'MCU log contains no log lines')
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
    require(re.search(r'^Available apps:$', text, re.M) is not None, 'MCU application list header missing')
    found = APP.findall(text)
    require(found and len({appid for _, appid in found}) == len(found), 'Invalid MCU application list')
    return {appid: name for name, appid in found}


def verdict(text):
    # Test commands end with the CLI status line from lib/cli/cli_status.h.
    statuses = re.findall(r'^RET: (\d+)$', clean(text), re.M)
    require(len(statuses) == 1, 'MCU command verdict missing')
    return {'status': int(statuses[0])}
