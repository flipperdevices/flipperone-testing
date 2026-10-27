"""Managed readiness and resource access through the existing fo-lab contract."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step


class Lab(Component):
    @step('Prepare the requested runtime state through fo-lab')
    def ready(self, state, report):
        return self.context.commands.run(['fo', 'state', 'dut0', state, '--report', str(report)], 'initial-state', timeout=240)

    @step('Wait for the leased DUT USB device')
    def wait_usb(self):
        return self.context.commands.run(['fo', 'wait', 'dut0', 'dut-usb', '--timeout', '30'], 'usb-after-reboot', timeout=35)
