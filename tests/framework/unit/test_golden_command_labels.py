"""PIN-06 (P-09): the distinct command labels of a Nightly on the real host path.

Research pin test P-09. Every distinct label the real ``Commands.run``/``transfer``/
``background`` see becomes one ``<label>.log`` in the run output, and every top-level
text file there is one evidence entry of the report archive, which holds at most 2048
entries (Pitfall 9: the limit is otherwise found only at the end of a 3.5-hour Nightly).
The golden run (tests/framework/fakes/device_stages.py) keeps ``Workloads._stage``,
``Ethernet.transfer``, ``Suite.collect`` and ``Commands`` real, so a new command or a
per-call label on these paths fails here.

The bounds are frozen for the milestone (D-02). Raising one is an owner decision tied
to the 1700-entry gate (D-10), never an edit to make a later phase pass.
"""
from pathlib import Path
import re

import pytest

from tests.framework.fakes.device_stages import run_golden_nightly

# Measured on today's code: clean-storage-reference, collect, dut-baseline, dut-cpu,
# dut-final-check, dut-memory, dut-selftests, dut-storage, dut-storage-after-reboot,
# dut-storage-removable, iperf-forward, iperf-reverse, network-server-forward,
# network-server-reverse.
MAX_GOLDEN_COMMAND_LABELS = 14
# Measured on today's code: the 14 label logs, iperf-forward.json, iperf-reverse.json
# and summary.json.
MAX_GOLDEN_OUTPUT_ENTRIES = 17
TEXT_SUFFIXES = ('.log', '.json', '.txt', '.csv')
RUN_UNIQUE = re.compile(r'\d{6,}|[0-9a-f]{8,}')


@pytest.fixture(scope='module')
def golden(tmp_path_factory):
    return run_golden_nightly(tmp_path_factory.mktemp('golden'))


def test_golden_run_labels_are_bounded_and_stable(golden):
    top = [path for path in Path(golden.output).iterdir() if path.is_file()]
    labels = sorted(path.stem for path in top if path.suffix == '.log')
    entries = sorted(path.name for path in top if path.suffix in TEXT_SUFFIXES)
    assert 'collect' in labels and 'dut-cpu' in labels, labels
    assert len(labels) <= MAX_GOLDEN_COMMAND_LABELS, labels
    assert len(entries) <= MAX_GOLDEN_OUTPUT_ENTRIES, entries
    unique = [label for label in labels if RUN_UNIQUE.search(label)]
    assert not unique, f'run-unique tokens make every call a new evidence entry: {unique}'
