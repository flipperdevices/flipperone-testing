"""Managed readiness and resource access through the existing fo-lab contract."""
import os

from fone_testing.domains.boot import parsers as boot_parsers
from fone_testing.infrastructure.lab.contracts import network_from_lease
from fone_testing.reporting.evidence.probe import scrub_json
from fone_testing.runtime.artifacts import read_json, write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step


class Lab(Component):
    @step('Prepare the {state} runtime state through fo-lab')
    def ready(self, state, report):
        return self.context.commands.run(['fo', 'state', 'dut0', state, '--report', str(report)], 'initial-state', timeout=240)

    @step('Switch the leased DUT runtime to {state} through fo-lab')
    def switch_runtime(self, state):
        if state not in ('mcu-standalone', 'linux'):
            raise Failure('Unsupported qualification runtime state')
        ctx = self.context
        # A failed transition must not leave the collector using stale SSH data.
        ctx.network = None
        path = ctx.output / ('runtime-' + state + '.json')
        path.unlink(missing_ok=True)
        try:
            self.ready(state, path)
            response = read_json(path)
        finally:
            if path.exists():
                try:
                    write_json(path, scrub_json(read_json(path), ctx.secrets))
                except (OSError, ValueError):
                    path.unlink(missing_ok=True)
        report = response.get('report', {})
        if response.get('ok') is not True or report.get('ok') is not True or report.get('state') != state:
            raise Failure('fo-lab did not prepare the requested runtime state: ' + state)
        if state == 'linux':
            _, ctx.network = network_from_lease(os.environ.get('FO_LEASE', '/run/fo/lease.json'))
            ctx.desktop_parser = boot_parsers.desktop
        else:
            ctx.desktop_parser = boot_parsers.standalone_desktop
        self.attach('Verified runtime state', {'state': state})

    @step('Wait for the host to enumerate the leased DUT USB device')
    def wait_usb(self):
        return self.context.commands.run(['fo', 'wait', 'dut0', 'dut-usb', '--timeout', '30'], 'usb-after-reboot', timeout=35)
