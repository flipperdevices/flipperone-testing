"""Observe faults in the leased job session without consuming host files."""
import os
from pathlib import Path

from fone_testing.infrastructure.lab.lease import leased_dut, read_lease
from fone_testing.reporting.evidence.probe import MAX_EVENT_LINE_BYTES, parse_object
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
        if self.recovered is not None and not isinstance(self.recovered, str):
            raise Failure('Invalid MCU recovery acknowledgement')
        self._binding = dict(session=self.session, lease=self.lease, phase='job')
        self._acknowledged = {self.recovered} if self.recovered else set()
        self._inode = None
        self._offset = 0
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

    def _mcu_fault(self, record):
        if (not isinstance(record, dict) or any(record.get(k) != v for k, v in self._binding.items())
                or not all(isinstance(record.get(k), str) and record[k] for k in ('channel', 'at', 'text'))
                or not isinstance(record.get('event_id', ''), str)):
            raise Failure('Invalid or foreign console fault evidence')
        return record['channel'] == 'mcu-log'

    def _journal_faults(self):
        # A watchdog or panic can replace the flag between SSH wait slices.
        # Read each complete journal line once per case, including all prior
        # acknowledgements (session.json only remembers the most recent).
        path = self.root / 'events.jsonl'
        try:
            stream = path.open('rb')
        except FileNotFoundError:
            return []
        pending = []
        with stream:
            info = os.fstat(stream.fileno())
            if self._inode == info.st_ino and info.st_size >= self._offset:
                stream.seek(self._offset)
            while True:
                offset = stream.tell()
                line = stream.readline(MAX_EVENT_LINE_BYTES + 1)
                if not line:
                    break
                if len(line) > MAX_EVENT_LINE_BYTES:
                    raise Failure('Console event exceeds size limit')
                if not line.strip():
                    continue
                try:
                    row = parse_object(line, 'events.jsonl')
                except ValueError:
                    if not line.endswith(b'\n'):
                        break  # Retry a partial append on the next wait slice.
                    raise
                if row.get('event') == 'fault' and self._mcu_fault(row):
                    pending.append(row)
                elif row.get('event') == 'mcu-crash-recovered':
                    # The broker writes these in the session's own journal.
                    if (any(row.get(k, v) != v for k, v in self._binding.items())
                            or not isinstance(row.get('event_id'), str) or not row['event_id']):
                        raise Failure('Invalid or foreign MCU recovery acknowledgement')
                    self._acknowledged.add(row['event_id'])
            self._inode, self._offset = info.st_ino, offset
        return pending

    def _read_fault(self):
        try:
            flag = read_json(self.root / 'crash_detected.flag')
        except FileNotFoundError:
            # The broker keeps the flag after recovery. No flag is the
            # normal path, even for long jobs with large event journals.
            return None
        mcu = self._mcu_fault(flag)
        if mcu and not self._acknowledged:
            return flag
        faults = self._journal_faults()
        if mcu:
            faults.append(flag)
        return next((row for row in faults if row.get('event_id') not in self._acknowledged), None)

    def check(self, output=None):
        if self.fault is None:
            try:
                self.fault = self._read_fault()
            except (OSError, ValueError) as error:
                raise Failure('Unreadable console fault evidence') from error
        if self.fault is not None:
            raise McuCrashed(self.dut['name'], self.fault, output)
