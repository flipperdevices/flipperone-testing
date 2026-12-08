"""Boot continuity expectations across product test checkpoints."""


def continuous_uptime(before, after, elapsed):
    assert elapsed >= 0 and 0 <= after - before and abs((after - before) - elapsed) <= 5, (
        'MCU uptime discontinuity: possible unexpected reset')


def completed_reboot(observed, reporting):
    with reporting.step('Require observations from the planned reboot'):
        assert observed is not None, 'No planned reboot was recorded; run the reboot scenario first'
        assert observed.before is not None, observed.error or 'No identity recorded before the reboot'
        assert observed.after is not None, observed.error or 'The planned reboot did not recover Linux'
    with reporting.step('Verify the planned reboot changed the boot ID'):
        assert observed.after.boot_id != observed.before.boot_id, 'Linux kept the original boot ID'
    return observed.after
