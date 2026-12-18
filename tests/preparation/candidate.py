"""Install or reuse the selected Linux/MCU candidate on its lease."""
import hashlib
from pathlib import Path
import shutil

from fone_testing.infrastructure.builds.mcu import FIRMWARE_NAME, MAX_UF2_BYTES
from fone_testing.infrastructure.lab.contracts import network_from_lease
from fone_testing.infrastructure.lab.lease import read_lease
from fone_testing.runtime.artifacts import read_json, write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.execution.qualification import Suite
from fone_testing.runtime.steps import step
from tests.preparation.receipts import installed_linux


class CandidatePreparation(Component):
    def __init__(self, suite: Suite):
        super().__init__(suite.resources)
        self.suite = suite
        self.lab = suite.lab

    @step('Reuse verified candidate preparation from this same lease')
    def reuse_preparation(self, directory):
        suite = self.suite
        directory = Path(directory)
        lease = read_lease()
        from tests.preparation.receipts import verified_preparation
        suite.initial, _, _ = verified_preparation(suite.candidate, directory, lease)
        if 'linux' not in suite.candidate:
            suite.expected = installed_linux(suite.initial)
        self.resources.network = network_from_lease(lease)
        for name in ('initial.json', 'prepared.json', 'lease-summary.json'):
            shutil.copyfile(directory / name, self.resources.output / name)


    @step('Install the selected firmware images and read the write receipts')
    def install_candidate(self):
        suite = self.suite
        candidate_dir = Path(suite.args.candidate_dir)
        includes_linux = 'linux' in suite.candidate
        with self.step('Bring the DUT to its linux baseline state through fo-lab'):
            suite.initial = self.lab.ready('linux', self.resources.output / 'initial.json')
        if not includes_linux:
            # No Linux is written: every later identity check expects the one already installed.
            suite.expected = installed_linux(suite.initial)
        mcu_path = candidate_dir / FIRMWARE_NAME
        with self.step('Verify the selected MCU image against its SHA-256'):
            if (mcu_path.is_symlink() or not mcu_path.is_file()
                    or mcu_path.stat().st_size > MAX_UF2_BYTES
                    or hashlib.sha256(mcu_path.read_bytes()).hexdigest() != suite.candidate['mcu']['sha256']):
                raise Failure('Selected MCU image is missing or has a different SHA-256')
        self.lab.upload('the MCU image', mcu_path, 'upload-mcu', timeout=60)
        if 'symbols' in suite.candidate['mcu']:
            symbols = candidate_dir / 'mcu.elf'
            with self.step('Verify the MCU ELF against the selected firmware publication'):
                if (symbols.is_symlink() or not symbols.is_file() or symbols.stat().st_size > 64 * 1024**2
                        or hashlib.sha256(symbols.read_bytes()).hexdigest() != suite.candidate['mcu']['symbols']['sha256']):
                    raise Failure('Selected MCU ELF is missing or has a different SHA-256')
            self.lab.upload('the MCU ELF', symbols, 'upload-mcu-symbols', timeout=60)
        if includes_linux:
            self.lab.upload('the Linux bundle', candidate_dir / 'bundle.tar.zst', 'upload', timeout=300)
        # Start the existing Linux runtime after an MCU-only flash so the
        # standalone phase can stop Linux and the CPU app from a known state.
        prepared = self.lab.prepare(candidate_dir / 'candidate.json', self.resources.output / 'prepared.json')
        self.attach('Candidate installation receipt', prepared)
        with self.step('Read the Linux SSH connection from the lease'):
            lease = read_lease()
            self.resources.network = network_from_lease(lease)
            write_json(self.resources.output / 'lease-summary.json', {k: lease[k] for k in ('lease', 'slot') if k in lease})
        return prepared

    @step('Read the MCU flash and readback receipt')
    def mcu_installation(self):
        suite = self.suite
        return read_json(self.resources.output / 'prepared.json')
