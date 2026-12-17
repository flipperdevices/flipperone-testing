"""Observe faults in the leased job session without consuming host files."""
from contextlib import ExitStack
import os
from pathlib import Path

from fone_testing.infrastructure.lab.lease import leased_dut, read_lease
from fone_testing.reporting.evidence.files import open_readonly
from fone_testing.reporting.evidence.probe import MAX_EVENT_BYTES, MAX_EVENT_LINE_BYTES, MAX_EVENTS, parse_object
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure, McuCrashed

# fo-lab retains at most 32 segments including the active journal.
MAX_SEGMENTS = 32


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

    def _segments(self, stack):
        # Pin the active file first. On rotation walk .1, .2, ... back to
        # the previous cursor so its unread tail precedes all newer files.
        def segment(file):
            stream = stack.enter_context(os.fdopen(open_readonly(file), 'rb'))
            return stream, os.fstat(stream.fileno())

        path = self.root / 'events.jsonl'
        try:
            active = segment(path)
        except FileNotFoundError:
            if self._inode is not None or any(self.root.glob('events.jsonl.[0-9]*')):
                raise Failure('Missing active console journal') from None
            return []
        segments = [active]
        _, current = active
        if current.st_ino != self._inode:
            suffixes = (p.name.removeprefix('events.jsonl.') for p in self.root.glob('events.jsonl.*'))
            oldest = max((int(s) for s in suffixes if s.isdecimal()), default=0)
            if oldest >= MAX_SEGMENTS:
                raise Failure('Too many console journal segments')
            for index in range(1, oldest + 1):
                try:
                    prior = segment(path.with_name(f'{path.name}.{index}'))
                except FileNotFoundError:
                    raise Failure('Gap in console journal segments') from None
                segments.append(prior)
                if prior[1].st_ino == self._inode:
                    break
            else:
                if self._inode is not None:
                    raise Failure('Lost console journal cursor')
            if path.stat().st_ino != current.st_ino:
                raise Failure('Console journal rotated while opening segments')
        stream, info = segments[-1]
        if info.st_size < self._offset:
            raise Failure('Truncated console journal')
        stream.seek(self._offset)
        segments.reverse()
        return segments

    def _journal_rows(self):
        with ExitStack() as stack:
            segments = self._segments(stack)
            if not segments:
                return
            # Bound this poll to the sizes observed at open, even if the
            # writer keeps appending. Commit the cursor only on success.
            if sum(info.st_size for _, info in segments) - self._offset > MAX_EVENT_BYTES:
                raise Failure('Console journal exceeds size limit')
            active, latest = segments[-1]
            count = 0
            need_start = not self._seen_records and len(segments) > 1
            for stream, info in segments:
                offset = stream.tell()
                while offset < info.st_size:
                    line = stream.readline(min(MAX_EVENT_LINE_BYTES + 1, info.st_size - offset))
                    if not line or len(line) > MAX_EVENT_LINE_BYTES:
                        raise Failure('Truncated or oversized console journal record')
                    if not line.endswith(b'\n'):
                        if stream is not active:
                            raise Failure('Incomplete record in archived console journal')
                        break  # Retry a partial append from the same offset.
                    offset += len(line)
                    if not line.strip():
                        continue
                    count += 1
                    if count > MAX_EVENTS:
                        raise Failure('Console journal exceeds record limit')
                    row = parse_object(line, 'events.jsonl')
                    if row.get('event') == 'session-start':
                        if (self._seen_records or count != 1 or 'phase' not in row
                                or not self._matches(row, partial=True)):
                            raise Failure('Unexpected session in console journal')
                        need_start = False
                    elif need_start:
                        raise Failure('Missing start of rotated console journal')
                    yield row
            if need_start:
                raise Failure('Empty rotated console journal')
            self._inode, self._offset = latest.st_ino, offset
            self._seen_records = self._seen_records or count > 0

    def _journal_faults(self):
        # session.json only remembers the most recent acknowledgement.
        pending = []
        for row in self._journal_rows():
            if row.get('event') == 'fault' and self._mcu_fault(row):
                pending.append(row)
            elif row.get('event') == 'mcu-crash-recovered':
                if (not self._matches(row, partial=True)
                        or not isinstance(row.get('event_id'), str) or not row['event_id']):
                    raise Failure('Invalid or foreign MCU recovery acknowledgement')
                self._acknowledged.add(row['event_id'])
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
