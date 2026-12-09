"""Acceptance of the shared reply format used by atomic DUT test helpers."""
from fone_testing.reporting.journal import replay_journal


def assert_helper_completed(reply, reporting):
    replay_journal(reporting, reply.get('steps'), execution=reply.get('host_timing'))
    with reporting.step('Verify the DUT helper completed and cleaned up'):
        assert reply['exit_code'] == 0 and reply.get('ok') is True, reply
    return reply['observation']
