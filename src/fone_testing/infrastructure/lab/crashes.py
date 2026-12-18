"""Observe faults in the leased job session without consuming host files."""
import os
from pathlib import Path

from fone_testing.infrastructure.lab.lease import leased_dut, read_lease
from fone_testing.reporting.evidence.probe import EvidenceError, journal_rows, journal_segments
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
        self._seen_records = False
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

    def _matches(self, record, *, partial=False):
        # Only fault records always carry the full binding. The session
        # header and recovery events may omit fields, never contradict them.
        return all(record.get(k, v if partial else None) == v for k, v in self._binding.items())

    def _mcu_fault(self, record):
        if (not isinstance(record, dict) or not self._matches(record)
                or not all(isinstance(record.get(k), str) and record[k] for k in ('channel', 'at', 'text'))
                or not isinstance(record.get('event_id', ''), str)):
            raise Failure('Invalid or foreign console fault evidence')
        return record['channel'] == 'mcu-log'

    def _journal_faults(self):
        pending = []
        path = self.root / 'events.jsonl'
        try:
            with journal_segments(path, since_inode=self._inode) as segments:
                stream, info = segments[0]
                if info.st_size < self._offset:
                    raise Failure('Truncated console journal')
                stream.seek(self._offset)
                need_start = not self._seen_records and len(segments) > 1
                count = 0
                for count, row in journal_rows(segments, allow_partial=True):
                    event = row.get('event')
                    if event == 'session-start':
                        if (self._seen_records or count != 1 or 'phase' not in row
                                or not self._matches(row, partial=True)):
                            raise Failure('Unexpected session in console journal')
                        need_start = False
                    elif need_start:
                        raise Failure('Missing start of rotated console journal')
                    elif event == 'fault' and self._mcu_fault(row):
                        pending.append(row)
                    elif event == 'mcu-crash-recovered':
                        if (not self._matches(row, partial=True)
                                or not isinstance(row.get('event_id'), str) or not row['event_id']):
                            raise Failure('Invalid or foreign MCU recovery acknowledgement')
                        self._acknowledged.add(row['event_id'])
                if need_start:
                    raise Failure('Empty rotated console journal')
                active, latest = segments[-1]
                self._inode, self._offset = latest.st_ino, active.tell()
                self._seen_records = self._seen_records or count > 0
        except FileNotFoundError:
            if self._inode is not None or any(self.root.glob('events.jsonl.[0-9]*')):
                raise Failure('Missing active console journal') from None
        except EvidenceError as error:
            raise Failure(str(error)) from error
        return pending

    def _read_fault(self):
        try:
            flag = read_json(self.root / 'crash_detected.flag')
        except FileNotFoundError:
            # The broker keeps the flag after recovery. No flag is the
            # normal path, even for long jobs with large event journals.
            return None
        mcu = self._mcu_fault(flag)
        # Always read the journal: the lab can acknowledge a fault after this guard was created.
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
