"""Expected Linux recovery after a planned reboot."""


def completed_reboot(observed, reporting):
    with reporting.step('Require observations from the planned reboot'):
        assert observed is not None, 'No planned reboot was recorded; run the reboot scenario first'
        assert observed.before is not None, observed.error or 'No identity recorded before the reboot'
        assert observed.after is not None, observed.error or 'The planned reboot did not recover Linux'
    with reporting.step('Verify the planned reboot changed the boot ID'):
        assert observed.after.boot_id != observed.before.boot_id, 'Linux kept the original boot ID'
    return observed.after
