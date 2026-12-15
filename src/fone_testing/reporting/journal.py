"""Render a bounded action journal, independently of device clients."""
import math
from fone_testing.runtime.errors import Failure

JOURNAL_ROWS = 64
JOURNAL_TEXT = 300


def replay_journal(reporting, journal, *, execution=None):
    if reporting is None:
        return
    if not isinstance(journal, list):
        return
    def number(value):
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and abs(value) <= 1e12 and math.isfinite(value))

    window = None
    if isinstance(execution, dict):
        start, stop = execution.get('started_at'), execution.get('finished_at')
        if number(start) and number(stop) and 0 <= start <= stop and stop - start <= 86400:
            window = (round(start * 1000), round(stop * 1000))
    cursor = 0
    for row in journal[:JOURNAL_ROWS]:
        if not isinstance(row, dict) or not isinstance(row.get('title'), str) or not row['title']:
            continue
        timing = None
        seconds, offset = row.get('seconds'), row.get('offset_seconds', cursor)
        if window is not None and number(seconds) and number(offset) and seconds >= 0 and offset >= 0:
            start = window[0] + round(offset * 1000)
            stop = start + round(seconds * 1000)
            if window[0] <= start <= stop <= window[1]:
                timing = (start, stop)
                cursor = offset + seconds
        try:
            options = {'timing': timing} if timing is not None else {}
            with reporting.step(row['title'][:JOURNAL_TEXT], **options):
                if row.get('status') != 'passed':
                    raise Failure(str(row.get('error') or 'This action failed on the DUT')[:JOURNAL_TEXT])
        except Failure:
            # The operation reports the scenario's own verdict after the replay.
            pass
