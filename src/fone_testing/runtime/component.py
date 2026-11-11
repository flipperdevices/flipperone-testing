"""Components share execution context, never ownership of a second lab lease."""
from contextlib import nullcontext

from fone_testing.runtime.errors import Failure

JOURNAL_ROWS = 64
JOURNAL_TEXT = 300


class Component:
    def __init__(self, context):
        self.context = context

    @property
    def reporting(self):
        return self.context.reporting

    def step(self, title):
        return self.reporting.step(title) if self.reporting is not None else nullcontext()

    def attach(self, title, value):
        if self.reporting is not None:
            self.reporting.attach_json(title, value)

    def replay(self, journal):
        """Show the actions a DUT helper reported as steps of the running operation.

        A helper runs one whole scenario on the device and returns the actions it
        performed. Each becomes a step carrying its outcome; the measured time
        stays in the helper's attached reply. The reply is device output, so
        its size and shape are bounded here.
        """
        if not isinstance(journal, list):
            return
        for row in journal[:JOURNAL_ROWS]:
            if not isinstance(row, dict) or not isinstance(row.get('title'), str) or not row['title']:
                continue
            try:
                with self.step(row['title'][:JOURNAL_TEXT]):
                    if row.get('status') != 'passed':
                        raise Failure(str(row.get('error') or 'This action failed on the DUT')[:JOURNAL_TEXT])
            except Failure:
                # The operation reports the scenario's own verdict after the replay.
                pass
