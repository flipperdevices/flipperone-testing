"""Bounded smoke access to an explicitly leased DUT, using the shared controller."""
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
            self.resources.secrets.append(password)
            self.resources.reporting.register_secret(password)
        response = self.lab.ready(state, self.resources.output / 'ready.json')
        self.resources.runtime_state = state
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
            self.resources.network = ssh_network(leased_dut(read_lease()))
        self.resources.reporting.attach_json('Prepared runtime identity', versions)


def smoke_state(component, requested):
    if component == 'linux':
        return 'linux'
    return requested
