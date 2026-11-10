"""Managed readiness and resource access through the existing fo-lab contract."""
from pathlib import Path

from fone_testing.domains.boot import parsers as boot_parsers
from fone_testing.infrastructure.lab.contracts import network_from_lease
from fone_testing.infrastructure.lab.lease import read_lease
from fone_testing.reporting.evidence.redaction import scrub_json
from fone_testing.runtime.artifacts import read_json, write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step


class Lab(Component):
    @step('Prepare the {state} runtime state through fo-lab')
    def ready(self, state, report):
        return self._ready(state, report)

    def _ready(self, state, report):
        """Bring the DUT to a state and return fo-lab's report of it, verified.

        fo-lab writes the report file and may put credentials in it. A report
        left by an earlier request is removed first, so it cannot pass for this
        one, and only a scrubbed copy stays on disk whatever the outcome.
        """
        report = Path(report)
        report.unlink(missing_ok=True)
        try:
            self.context.commands.run(['fo', 'state', 'dut0', state, '--report', str(report)],
                                      'initial-state', timeout=240)
            response = read_json(report)
        finally:
            self._scrub(report)
        observed = response.get('report', {})
        if response.get('ok') is not True or observed.get('ok') is not True or observed.get('state') != state:
            raise Failure('fo-lab did not prepare the requested runtime state: ' + state)
        return response

    def _scrub(self, report):
        if not report.exists():
            return
        try:
            write_json(report, scrub_json(read_json(report), self.context.secrets))
        except (OSError, ValueError):
            # An interrupted fo-lab can leave partial JSON that cannot be scrubbed.
            report.unlink(missing_ok=True)

    @step('Switch the leased DUT runtime to {state} through fo-lab')
    def switch_runtime(self, state):
        if state not in ('mcu-standalone', 'linux'):
            raise Failure('Unsupported qualification runtime state')
        ctx = self.context
        # A failed transition must not leave the collector using stale SSH data.
        ctx.network = None
        self.ready(state, ctx.output / ('runtime-' + state + '.json'))
        if state == 'linux':
            ctx.network = network_from_lease(read_lease())
            ctx.desktop_parser = boot_parsers.desktop
        else:
            ctx.desktop_parser = boot_parsers.standalone_desktop
        self.attach('Verified runtime state', {'state': state})

    @step('Wait for the host to enumerate the leased DUT USB device')
    def wait_usb(self):
        return self.context.commands.run(['fo', 'wait', 'dut0', 'dut-usb', '--timeout', '30'], 'usb-after-reboot', timeout=35)
