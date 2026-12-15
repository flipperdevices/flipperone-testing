"""Read the broker's last fault for the current lease. Never consume host files."""
import os
from pathlib import Path

from fone_testing.infrastructure.lab.lease import leased_dut, read_lease
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure, McuCrashed


class CrashGuard:
    def __init__(self, directory, lease, dut):
        self.dut = dut
        self.root = directory / dut['place']
        self.lease = lease
        metadata = read_json(self.root / 'session.json')
        if (metadata.get('lease') != lease or metadata.get('place') != dut['place']
                or metadata.get('phase') != 'job' or not metadata.get('id')):
            raise Failure('Console session does not match the leased DUT')
        self.session = metadata['id']
        self.recovered = metadata.get('recovered_mcu_event')
        self.fault = None

    @classmethod
    def managed(cls):
        directory = os.getenv('FO_LOG_DIR')
        if not directory:
            return None
        lease = read_lease()
        dut = leased_dut(lease)
        if dut.get('kind') != 'probe':
            return None
        return cls(Path(directory), lease['lease'], dut)

    def check(self, output=None):
        # Latch the first MCU fault in this case. Keep it even if a
        # watchdog or kernel panic subsequently replaces the shared flag.
        if self.fault is None:
            try:
                flag = read_json(self.root / 'crash_detected.flag')
            except FileNotFoundError:
                return
            except (OSError, ValueError) as error:
                raise Failure('Unreadable console fault evidence') from error
            if (not isinstance(flag, dict) or flag.get('session') != self.session
                    or flag.get('lease') != self.lease or flag.get('phase') != 'job'
                    or not all(isinstance(flag.get(k), str) and flag[k] for k in ('channel', 'at', 'text'))):
                raise Failure('Invalid or foreign console fault evidence')
            if flag['channel'] != 'mcu-log' or (self.recovered and flag.get('event_id') == self.recovered):
                return
            self.fault = flag
        raise McuCrashed(self.dut['name'], self.fault, output)
