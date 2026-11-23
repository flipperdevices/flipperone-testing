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
import hashlib
from pathlib import Path
import re

import pytest

from tests.framework.fakes import frozen
from tests.framework.fakes.device_stages import run_golden_nightly
from tests.framework.fakes.frozen import guard, nightly, stage_tools, sudo_shim
from tests.framework.fakes.frozen.guard import rebound_names
from tests.framework.fakes.frozen.nightly import NIGHTLY_SEQUENCE
from tests.framework.fakes.frozen.stage_tools import unfrozen_fakes

FROZEN = Path(frozen.__file__).parent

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


# sha256 of every frozen file this module relies on, each file whole (D-02).
FROZEN_DIGESTS = {
    '__init__.py': 'fcf726a4efc0d5f8ef93c34a29076f73a553f0d3109d49d92d5c081cd48ac0b9',
    'guard.py': 'ee2588385ed74e384adf63d1a2f2b2a541b0cd1a0dda1153359b7838e8c2e62e',
    'nightly.py': '255cb45c76c545579d8a24e7adcc2e7b5e87a22e8519b2af44287886152c95e0',
    'stage_tools.py': 'a41641f73eccd7e0728be1fba24fef27a97a77c327041743cdd307b8cd370766',
    'sudo_shim.py': '6164b4192acbcbd7448ad97f3ec5632d17a7c69fa3bbb5ab9b3c533ebb4817bb',
}
FROZEN_MODULES = (frozen, guard, nightly, stage_tools, sudo_shim)


def check_frozen_contract():
    """Every frozen file is unchanged and still holds what it defines (no adapter rebound a name)."""
    digests = {name: hashlib.sha256((FROZEN / name).read_bytes()).hexdigest() for name in FROZEN_DIGESTS}
    assert digests == FROZEN_DIGESTS
    rebound = {module.__name__: rebound_names(module) for module in FROZEN_MODULES}
    assert {name: names for name, names in rebound.items() if names} == {}


@pytest.fixture(scope='module', autouse=True)
def frozen_contract():
    check_frozen_contract()
    yield
    check_frozen_contract()


@pytest.fixture(scope='module')
def golden(tmp_path_factory):
    run = run_golden_nightly(tmp_path_factory.mktemp('golden'), NIGHTLY_SEQUENCE)
    # The fakes on disk and the tools that ran are exactly the frozen sources (MR-02).
    assert unfrozen_fakes(run.root) == []
    return run


def test_golden_run_labels_are_bounded_and_stable(golden):
    top = [path for path in Path(golden.output).iterdir() if path.is_file()]
    labels = sorted(path.stem for path in top if path.suffix == '.log')
    entries = sorted(path.name for path in top if path.suffix in TEXT_SUFFIXES)
    assert 'collect' in labels and 'dut-cpu' in labels, labels
    assert len(labels) <= MAX_GOLDEN_COMMAND_LABELS, labels
    assert len(entries) <= MAX_GOLDEN_OUTPUT_ENTRIES, entries
    unique = [label for label in labels if RUN_UNIQUE.search(label)]
    assert not unique, f'run-unique tokens make every call a new evidence entry: {unique}'


def test_frozen_fake_contract_is_unchanged():
    check_frozen_contract()
