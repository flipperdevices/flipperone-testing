"""Product-owned reboot sequence and the condition awaited by recovery checks."""
import time
from fone_testing.platforms.linux.client import Linux, LinuxIdentity
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost
from fone_testing.runtime.steps import step


@step('Restart Linux and wait for a new boot ID')
def reboot_linux(linux: Linux, old_boot: str, reporting, *, timeout: int = 240) -> LinuxIdentity:
    linux.request_reboot()
    deadline = min(linux.resources.deadline, time.time() + timeout)
    last_error = None
    while time.time() < deadline:
        time.sleep(5)
        try:
            observed = linux.identity('after-reboot')
        except (ConnectionLost, CommandTimeout) as error:
            last_error = error
            continue
        if observed.boot_id != old_boot:
            return observed
    raise AssertionError('Linux did not return a new boot ID within the reboot budget') from last_error
