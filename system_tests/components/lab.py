"""Managed preparation and readiness; programmers remain in fo-lab."""
from pathlib import Path

from reporting.steps import step
from system_tests.component import Component
from system_tests.artifacts import read_json, write_json
from system_tests.errors import Failure
from system_tests.transport import redact
import hashlib
import os
from system_tests.contracts import check_prepare, check_mcu_prepare, network_from_lease

class Lab(Component):
    @step('Install and verify the selected Linux and MCU images')
    def install_candidate(self):
        ctx = self.context
        candidate_dir = Path(ctx.args.candidate_dir)
        ctx.commands.run(['fo', 'state', 'dut0', 'linux', '--report', str(ctx.output / 'initial.json')],
                     'initial-state', timeout=240)
        ctx.initial = read_json(ctx.output / 'initial.json')
        write_json(ctx.output / 'initial.json', redact(ctx.initial))
        if ctx.initial.get('ok') is not True:
            raise Failure('initial baseline was not ready')
        mcu_path = candidate_dir / 'mcu-swd.uf2'
        if (mcu_path.is_symlink() or not mcu_path.is_file()
                or mcu_path.stat().st_size > 32 * 1024**2
                or hashlib.sha256(mcu_path.read_bytes()).hexdigest() != ctx.candidate['mcu']['sha256']):
            raise Failure('Selected MCU image is missing or has a different SHA-256')
        ctx.commands.run(['fo', 'upload', str(mcu_path)], 'upload-mcu', timeout=60)
        ctx.commands.run(['fo', 'upload', str(candidate_dir / 'bundle.tar.zst')], 'upload', timeout=300)
        ctx.commands.run(['fo', 'prepare', 'dut0', '--manifest', str(candidate_dir / 'candidate.json'),
                      '--state', 'linux', '--report', str(ctx.output / 'prepared.json')],
                     'prepare', timeout=1500)
        prepared = read_json(ctx.output / 'prepared.json')
        write_json(ctx.output / 'prepared.json', redact(prepared))
        check_prepare(ctx.candidate, prepared)
        self.attach('Verified candidate installation', {
            'expected': ctx.candidate,
            'observed': prepared['report']['versions'],
            'writes': [{'component': item['name'],
                        'verified': item.get('result', {}).get('verified'),
                        'sha256': item.get('result', {}).get('sha256')}
                       for item in prepared['report']['steps'] if item['name'] in ('flash-linux', 'flash-mcu')],
        })
        lease, ctx.network = network_from_lease(os.environ.get('FO_LEASE', '/run/fo/lease.json'))
        write_json(ctx.output / 'lease-summary.json', {k: lease[k] for k in ('lease', 'slot') if k in lease})

    @step('Prepare the requested runtime state through fo-lab')
    def ready(self, state, report):
        return self.context.commands.run(['fo', 'state', 'dut0', state, '--report', str(report)], 'initial-state', timeout=240)

    @step('Verify MCU flash readback and installed identity')
    def verify_mcu_installation(self):
        ctx = self.context
        check_mcu_prepare(ctx.candidate, read_json(ctx.output / 'prepared.json'))

    @step('Wait for the leased DUT USB device')
    def wait_usb(self):
        return self.context.commands.run(['fo', 'wait', 'dut0', 'dut-usb', '--timeout', '30'], 'usb-after-reboot', timeout=35)
