"""Attribute a leased MCU crash to the open pytest case, including finalizers."""
import pytest

from fone_testing.infrastructure.lab.crashes import CrashGuard
from fone_testing.reporting.allure.mcu_crashes import crash_stack, fault_key
from fone_testing.runtime.errors import Failure, McuCrashed

_GUARD = pytest.StashKey[CrashGuard]()
_FAILED = pytest.StashKey[bool]()


def quarantine_reason(resources):
    if resources and resources.quarantined:
        return 'DUT controller quarantined: ' + resources.reporting.sanitizer.clean_text(resources.quarantined)
    return None


def attach_crash(controller, guard):
    reporting = controller.resources.reporting
    reporting.attach_json('MCU crash', dict(dut=guard.dut['name'], place=guard.dut['place'],
                                             phase=guard.phase, fault=guard.fault))
    try:
        report = controller.lab.crash_report(guard.dut, controller.resources.output)
        match = next((entry for entry in report.get('crashes', [])
                      if entry.get('session') == guard.session and entry.get('lease') == guard.lease
                      and fault_key(entry['fault']) == fault_key(guard.fault)), None)
        if match is None:
            details = report.get('error') or 'No matching host capture'
        else:
            reporting.attach_json('MCU crash capture', match)
            details = '\n'.join(filter(None, (match.get('error'), match.get('storage_error'),
                                              match.get('symbols_error'), crash_stack(match))))
    except (OSError, ValueError, Failure, KeyError, TypeError, AttributeError) as error:
        # A malformed optional report must not replace the original product failure.
        details = 'MCU crash report unavailable: ' + str(error)
    reporting.attach_text('MCU crash diagnostics', details)


def guard_case(request, controller, after_teardown):
    guard = CrashGuard.managed()
    if guard is None:
        return
    item = request.node
    item.stash[_GUARD] = controller.resources.crash_guard = guard
    guard.phase = 'before case'

    def finish():
        controller.resources.crash_guard = None
        try:
            guard.check()
        except McuCrashed as crash:
            try:
                # Both the workflow gate and the units process require this
                # binding. Withhold it even if recovery is interrupted after
                # the host acknowledges the reset but before SSH is usable.
                binding = controller.resources.output / 'lease-summary.json'
                pending = binding.with_name('lease-summary.recovering.json')
                prepared = binding.exists()
                if prepared:
                    binding.replace(pending)
                attach_crash(controller, guard)
                event_id = guard.fault.get('event_id')
                if not event_id:
                    raise Failure('Cannot acknowledge a crash without an event ID')
                state = controller.lab.reboot_after_crash(guard)
                resumed = CrashGuard.managed()
                if not resumed or resumed.session != guard.session or resumed.recovered != event_id:
                    raise Failure('Missing MCU crash recovery acknowledgement')
                resumed.check()
                controller._device_inventories = {}
                if prepared:
                    pending.replace(binding)
                recovery = dict(ok=True, state=state, event_id=event_id)
            except Exception as error:
                # A recovery failure never replaces the test's original verdict.
                controller.resources.quarantined = f'{crash}; recovery failed: {error}'
                recovery = dict(ok=False, error=str(error))
            controller.resources.reporting.attach_json('MCU crash recovery', recovery)
            if not item.stash.get(_FAILED, False):
                raise

    after_teardown(finish)
    guard.check()
    guard.phase = 'setup'


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    guard = item.stash.get(_GUARD, None)
    if not guard:
        return (yield)
    guard.phase = 'call'
    try:
        result = yield
        guard.check()
        return result
    finally:
        if not guard.fault:
            guard.phase = 'teardown'


def record_failure(item):
    if _GUARD in item.stash:
        item.stash[_FAILED] = True
