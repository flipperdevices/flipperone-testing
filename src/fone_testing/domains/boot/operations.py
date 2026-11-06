"""Product boot operations over an existing Linux platform connection."""
import subprocess
import time
import uuid

from . import parsers
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step
from fone_testing.runtime.errors import Failure
from fone_testing.domains.boot.contracts import require_identity


class Boot(Component):
    @step('Restart Linux and wait for the selected image')
    def reboot(self, expected, old_boot):
        ctx = self.context
        unit = 'fone-nightly-reboot-' + ctx.run_id + '-' + uuid.uuid4().hex[:10]
        ctx.shell.run(['sudo', '-n', 'systemd-run', '--unit=' + unit,
                            '--on-active=2s', 'systemctl', 'reboot'], 'request-reboot')
        deadline = min(ctx.deadline, time.time() + 240)
        while time.time() < deadline:
            time.sleep(5)
            try:
                observed = ctx.dut.linux._identity('after-reboot')
                require_identity(expected, observed.as_dict())
                if observed.boot_id != old_boot:
                    return observed
            except (Failure, subprocess.TimeoutExpired, ValueError):
                continue
        raise Failure('planned reboot did not return the candidate via SSH within 240 seconds')


    @step('Read the MCU desktop application')
    def desktop(self, checkpoint='before'):
        return self.context.dut.mcu._check('desktop get_run_app', getattr(self.context, 'desktop_parser', parsers.desktop), checkpoint=checkpoint)


    @step('Read MCU uptime')
    def uptime(self, checkpoint='before'):
        return self.context.dut.mcu._check('uptime', parsers.uptime, checkpoint=checkpoint)
