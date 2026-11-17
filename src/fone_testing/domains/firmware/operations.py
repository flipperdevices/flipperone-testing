"""firmware operations on the prepared MCU."""
import hashlib
from pathlib import Path
import shutil

from fone_testing.infrastructure.lab.contracts import network_from_lease
from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.infrastructure.lab.lease import read_lease
from fone_testing.runtime.artifacts import read_json, write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step
from . import parsers
from .contracts import check_mcu_prepare, check_prepare


class Firmware(Component):
    @step('Verify MCU firmware and hardware identity')
    def identity(self, checkpoint='before'):
        ctx = self.context
        uid = ctx.initial.get('report', {}).get('versions', {}).get('mcu', {}).get('rp2350_hardware_uid')
        return self.context.dut.mcu._check('device_info', parsers.identity, ctx.candidate['mcu']['expect'], uid,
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

    @step('Verify Linux to MCU interconnect: {action}')
    def interconnect(self, action, checkpoint='before'):
        if action not in ('exchange', 'led'):
            raise ValueError('Unknown MCU interconnect check')
        ctx = self.context
        # Read both live identities before every bus operation, even if another
        # identity testcase failed. Never exercise an unverified Linux/MCU pair.
        self.verify_live_pair(checkpoint + '-' + action)
        script = (AGENTS_ROOT / 'mcu_interconnect.py').read_text()
        response = ctx.shell.run(['sudo', '-n', 'timeout', '--kill-after=5', '20',
                                  'python3', '-c', script, action],
                                 checkpoint + '-interconnect-' + action, timeout=30)
        value = json_reply(response.stdout, 'MCU interconnect')
        self.attach('MCU interconnect observation', value)
        return value

    @step('Verify the live Linux and MCU candidate identities')
    def verify_live_pair(self, checkpoint):
        from fone_testing.domains.boot.contracts import require_identity
        ctx = self.context
        require_identity(ctx.expected, ctx.dut.linux.identity(checkpoint).as_dict())
        self.identity(checkpoint=checkpoint)

    @step('Reuse verified candidate preparation from this same lease')
    def reuse_preparation(self, directory):
        ctx = self.context
        directory = Path(directory)
        lease = read_lease()
        binding = read_json(directory / 'lease-summary.json')
        if (not isinstance(binding.get('lease'), str) or not binding['lease']
                or binding['lease'] != lease.get('lease')):
            raise Failure('Prepared candidate belongs to a different or unknown lease')
        prepared = read_json(directory / 'prepared.json')
        check_prepare(ctx.candidate, prepared)
        check_mcu_prepare(ctx.candidate, prepared)
        ctx.initial = read_json(directory / 'initial.json')
        ctx.network = network_from_lease(lease)
        for name in ('initial.json', 'prepared.json', 'lease-summary.json'):
            shutil.copyfile(directory / name, ctx.output / name)


    @step('Install and verify the selected firmware images')
    def install_candidate(self):
        ctx = self.context
        candidate_dir = Path(ctx.args.candidate_dir)
        includes_linux = 'linux' in ctx.candidate
        initial_state = 'linux' if includes_linux else 'mcu'
        with self.step('Bring the DUT to its ' + initial_state + ' baseline state through fo-lab'):
            ctx.initial = ctx.dut.lab._ready(initial_state, ctx.output / 'initial.json')
        mcu_path = candidate_dir / 'mcu-swd.uf2'
        with self.step('Verify the selected MCU image against its SHA-256'):
            if (mcu_path.is_symlink() or not mcu_path.is_file()
                    or mcu_path.stat().st_size > 32 * 1024**2
                    or hashlib.sha256(mcu_path.read_bytes()).hexdigest() != ctx.candidate['mcu']['sha256']):
                raise Failure('Selected MCU image is missing or has a different SHA-256')
        ctx.dut.lab.upload('the MCU image', mcu_path, 'upload-mcu', timeout=60)
        if includes_linux:
            ctx.dut.lab.upload('the Linux bundle', candidate_dir / 'bundle.tar.zst', 'upload', timeout=300)
        # Start the existing Linux runtime after an MCU-only flash so the
        # standalone phase can stop Linux and the CPU app from a known state.
        prepared = ctx.dut.lab.prepare(candidate_dir / 'candidate.json', ctx.output / 'prepared.json')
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
            lease = read_lease()
            ctx.network = network_from_lease(lease)
            write_json(ctx.output / 'lease-summary.json', {k: lease[k] for k in ('lease', 'slot') if k in lease})

    @step('Verify MCU flash readback and installed identity')
    def verify_mcu_installation(self):
        ctx = self.context
        check_mcu_prepare(ctx.candidate, read_json(ctx.output / 'prepared.json'))
