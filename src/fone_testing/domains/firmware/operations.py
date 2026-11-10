"""firmware operations on the prepared MCU."""
import hashlib
import os
from pathlib import Path
from fone_testing.runtime.artifacts import read_json, write_json
from fone_testing.runtime.errors import Failure
from fone_testing.infrastructure.transports.commands import redact
from fone_testing.infrastructure.lab.contracts import network_from_lease
from .contracts import check_prepare, check_mcu_prepare
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step
from . import parsers


class Firmware(Component):
    @step('Verify MCU firmware and hardware identity')
    def identity(self, checkpoint='before'):
        ctx = self.context
        from fone_testing.domains.firmware.parsers import identity
        uid = ctx.initial.get('report', {}).get('versions', {}).get('mcu', {}).get('rp2350_hardware_uid')
        return self.context.dut.mcu._check('device_info', identity, ctx.candidate['mcu']['expect'], uid,
                              checkpoint=checkpoint)

    @step('Run the MCU embedded unit tests')
    def unit_tests(self, checkpoint='before'):
        return self.context.dut.mcu._check('unit_tests', parsers.unit_tests, checkpoint=checkpoint, timeout=60)

    @step('Read the MCU log buffer')
    def log(self, checkpoint='before'):
        return self.context.dut.mcu._check('dmesg', parsers.log, checkpoint=checkpoint, timeout=30)

    @step('Scan the MCU {bus} I2C bus')
    def i2c_devices(self, bus, checkpoint='before'):
        return self.context.dut.mcu._check('i2c search ' + bus, parsers.i2c_devices, bus, checkpoint=checkpoint,
                                           timeout=30)

    @step('List the MCU applications')
    def apps(self, checkpoint='before'):
        return self.context.dut.mcu._check('desktop list_apps', parsers.apps, checkpoint=checkpoint)

    @step('Request MCU haptic effect {effect} for {duration_ms} ms')
    def haptic(self, effect, duration_ms, checkpoint='before'):
        return self.context.dut.mcu._check(f'hmi_test haptic {effect} {duration_ms}', parsers.verdict,
                                           checkpoint=checkpoint)


    @step('Install and verify the selected firmware images')
    def install_candidate(self):
        ctx = self.context
        candidate_dir = Path(ctx.args.candidate_dir)
        includes_linux = 'linux' in ctx.candidate
        initial_state = 'linux' if includes_linux else 'mcu'
        with self.step('Bring the DUT to its ' + initial_state + ' baseline state through fo-lab'):
            ctx.commands.run(['fo', 'state', 'dut0', initial_state, '--report', str(ctx.output / 'initial.json')],
                         'initial-state', timeout=240)
            ctx.initial = read_json(ctx.output / 'initial.json')
            write_json(ctx.output / 'initial.json', redact(ctx.initial))
            if ctx.initial.get('ok') is not True:
                raise Failure('initial baseline was not ready')
        mcu_path = candidate_dir / 'mcu-swd.uf2'
        with self.step('Verify the selected MCU image against its SHA-256'):
            if (mcu_path.is_symlink() or not mcu_path.is_file()
                    or mcu_path.stat().st_size > 32 * 1024**2
                    or hashlib.sha256(mcu_path.read_bytes()).hexdigest() != ctx.candidate['mcu']['sha256']):
                raise Failure('Selected MCU image is missing or has a different SHA-256')
        with self.step('Upload the MCU image to fo-lab'):
            ctx.commands.run(['fo', 'upload', str(mcu_path)], 'upload-mcu', timeout=60)
        if includes_linux:
            with self.step('Upload the Linux bundle to fo-lab'):
                ctx.commands.run(['fo', 'upload', str(candidate_dir / 'bundle.tar.zst')], 'upload', timeout=300)
        # Start the existing Linux runtime after an MCU-only flash so the
        # standalone phase can stop Linux and the CPU app from a known state.
        with self.step('Write the candidate and start Linux through fo-lab'):
            ctx.commands.run(['fo', 'prepare', 'dut0', '--manifest', str(candidate_dir / 'candidate.json'),
                          '--state', 'linux', '--report', str(ctx.output / 'prepared.json')],
                         'prepare', timeout=1500)
            prepared = read_json(ctx.output / 'prepared.json')
            write_json(ctx.output / 'prepared.json', redact(prepared))
        with self.step('Verify the installation report against the selected candidate'):
            if includes_linux:
                check_prepare(ctx.candidate, prepared)
            else:
                check_mcu_prepare(ctx.candidate, prepared)
            self.attach('Verified candidate installation', {
                'expected': ctx.candidate,
                'observed': prepared['report']['versions'],
                'writes': [{'component': item['name'],
                            'verified': item.get('result', {}).get('verified'),
                            'sha256': item.get('result', {}).get('sha256')}
                           for item in prepared['report']['steps'] if item['name'] in ('flash-linux', 'flash-mcu')],
            })
        with self.step('Read the Linux SSH connection from the lease'):
            lease, ctx.network = network_from_lease(os.environ.get('FO_LEASE', '/run/fo/lease.json'))
            write_json(ctx.output / 'lease-summary.json', {k: lease[k] for k in ('lease', 'slot') if k in lease})

    @step('Verify MCU flash readback and installed identity')
    def verify_mcu_installation(self):
        ctx = self.context
        check_mcu_prepare(ctx.candidate, read_json(ctx.output / 'prepared.json'))
