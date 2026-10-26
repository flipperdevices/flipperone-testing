"""Bounded smoke access to an explicitly leased DUT, using the shared controller."""
import ipaddress
import os
import re
import time

from fone_testing.domains.boot import parsers as mcu_boot
from fone_testing.reporting.evidence.probe import scrub_json
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.artifacts import read_json, write_json


class PreparedDut(RunContext):
    def prepare(self, component, state):
        if component not in ('linux', 'mcu') or state not in ('linux', 'mcu', 'mcu-standalone'):
            raise Failure('Invalid smoke component/state')
        if (component == 'linux') != (state == 'linux'):
            raise Failure('Smoke state does not match its component')
        # Preparation belongs to fo-lab. These tests consume its result, without
        # re-testing leases, resource isolation, baseline restore or programmers.
        initial = read_json(os.environ.get('FO_LEASE', '/run/fo/lease.json'))
        for dut in initial.get('duts', []):
            password = dut.get('network', {}).get('password')
            if password:
                self.secrets.append(password)
                self.reporting.register_secret(password)
        ready = self.output / 'ready.json'
        ready.unlink(missing_ok=True)
        try:
            self.dut.lab.ready(state, ready)
            response = read_json(ready)
        finally:
            if ready.exists():
                try:
                    write_json(ready, scrub_json(read_json(ready), self.secrets))
                except (OSError, ValueError):
                    ready.unlink(missing_ok=True)
        report = response.get('report', {})
        if response.get('ok') is not True or report.get('ok') is not True or report.get('state') != state:
            raise Failure('fo-lab did not prepare the requested smoke state')
        versions = report.get('versions', {})
        self.initial = response
        self.candidate = {'mcu': {'expect': {k: versions.get('mcu', {}).get(k) for k in
            ('rp2350_firmware_commit', 'rp2350_firmware_commit_dirty', 'rp2350_firmware_target')}}}
        expected = self.candidate['mcu']['expect']
        if (not re.fullmatch(r'[0-9a-f]{7,40}', str(expected['rp2350_firmware_commit']))
                or expected['rp2350_firmware_commit_dirty'] != 'false'
                or expected['rp2350_firmware_target'] != '2'):
            raise Failure('Prepared MCU identity is incomplete or not a clean target-2 build')
        if not re.fullmatch(r'[0-9a-f]{16}', str(versions['mcu'].get('rp2350_hardware_uid'))):
            raise Failure('Prepared MCU hardware UID is missing or invalid')
        if component == 'linux':
            self.expected = versions.get('linux', {})
            if not all(isinstance(self.expected.get(k), str) and self.expected[k]
                       for k in ('BUILD_ID', 'kernel', 'profile')):
                raise Failure('Prepared Linux identity is incomplete')
            lease = read_json(os.environ.get('FO_LEASE', '/run/fo/lease.json'))
            dut = next((d for d in lease.get('duts', []) if d.get('name') == 'dut0'), {})
            self.network = dut.get('network')
            if not isinstance(self.network, dict) or not all(self.network.get(k) for k in ('address', 'username')):
                raise Failure('Prepared Linux has no SSH connection')
            ipaddress.ip_address(self.network['address'])
            if not re.fullmatch(r'[a-z_][a-z0-9_-]*', self.network['username']):
                raise Failure('Invalid prepared SSH username')
        else:
            self.desktop_parser = mcu_boot.standalone_desktop if state == 'mcu-standalone' else mcu_boot.smoke_desktop
            self.mcu_uptime_before = self.dut.boot.uptime(checkpoint='smoke-start')
            self.mcu_uptime_clock = time.monotonic()
        self.reporting.attach_json('Prepared runtime identity', versions)


def smoke_state(component, requested):
    if component == 'linux':
        return 'linux'
    return requested
