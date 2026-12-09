"""Explicit case keys keep identity independent of source layout."""
from fone_testing.reporting.evidence.sanitize import Sanitizer


def test_source_move_preserves_explicit_case_key_and_keeps_checkpoints_separate():
    sanitizer = Sanitizer()
    base = {'testCaseId': 'stable.case', 'parameters': [{'name': 'checkpoint', 'value': 'before'}]}
    old = sanitizer.clean_result({**base, 'fullName': 'tests.old#test_check'})
    new = sanitizer.clean_result({**base, 'fullName': 'tests.moved#test_renamed'})
    later = sanitizer.clean_result({**new, 'parameters': [{'name': 'checkpoint', 'value': 'after'}]})
    assert new['fullName'] == 'tests.moved#test_renamed'
    assert new['historyId'] == old['historyId']
    assert later['historyId'] != new['historyId']
