"""firmware observations from the MCU diagnostic protocol."""
import re
from fone_testing.platforms.mcu.parsers import clean, properties, require


def identity(text, expected, uid):
    value = properties(text)
    require(all(value.get(k) == v for k, v in expected.items()), 'MCU candidate identity mismatch')
    require(bool(re.fullmatch(r'[0-9a-f]{16}', uid)) and value.get('rp2350_hardware_uid') == uid,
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
