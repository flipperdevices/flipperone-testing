"""Bounded smoke access to an explicitly leased DUT, using the shared controller."""
import time

from fone_testing.domains.boot import parsers as mcu_boot
from fone_testing.infrastructure.lab.lease import lease_passwords, leased_dut, read_lease, ssh_network
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure


class PreparedDut(RunContext):
    def prepare(self, component, state):
        if component not in ('linux', 'mcu') or state not in ('linux', 'mcu', 'mcu-standalone'):
            raise Failure('Invalid smoke component/state')
        if (component == 'linux') != (state == 'linux'):
            raise Failure('Smoke state does not match its component')
        # Preparation belongs to fo-lab. These tests consume its result, without
        # re-testing leases, resource isolation, baseline restore or programmers.
        for password in lease_passwords(read_lease()):
            self.secrets.append(password)
            self.reporting.register_secret(password)
        response = self.dut.lab.ready(state, self.output / 'ready.json')
        versions = response['report'].get('versions', {})
        self.initial = response
        self.candidate = {'mcu': {'expect': {k: versions.get('mcu', {}).get(k) for k in
            ('rp2350_firmware_commit', 'rp2350_firmware_commit_dirty', 'rp2350_firmware_target')}}}
        # Product identity policy belongs to its own testcase. A dirty MCU build
        # or missing version field must not poison this shared fixture and hide
        # otherwise reachable Linux/MCU capabilities.
        if component == 'linux':
            self.expected = versions.get('linux', {})
            # fo-lab may have moved the DUT to another address while preparing it.
            self.network = ssh_network(leased_dut(read_lease()))
        else:
            self.desktop_parser = mcu_boot.standalone_desktop if state == 'mcu-standalone' else mcu_boot.smoke_desktop
            try:
                self.mcu_uptime_before = self.dut.boot.uptime(checkpoint='smoke-start')
                self.mcu_uptime_clock = time.monotonic()
            except (AssertionError, Failure, ValueError) as error:
                self.mcu_uptime_baseline_error = str(error)
                self.reporting.attach_text('MCU continuity baseline unavailable', str(error))
        self.reporting.attach_json('Prepared runtime identity', versions)


def smoke_state(component, requested):
    if component == 'linux':
        return 'linux'
    return requested
