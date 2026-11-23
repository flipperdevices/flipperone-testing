"""PIN-06 (research pin test P-09, weaker second bound): distinct command labels of the fake full run.

The Nightly evidence archive holds one entry per distinct command label log and is
limited to 2048 entries; a label that grows per run is found only at the end of a full
Nightly. This module counts the distinct command steps the fake full run
(FAKE_CONTROLLER, mode ``passed``) records, and holds that count at exactly what was
measured today: at most (a new command label) and at least (the count still measures
something).

What it can and cannot detect, honestly:

- A command step is a step carrying a ``command`` parameter (``Commands.record``), not a
  title prefix, so renaming the step titles (Phase 4, O3) neither empties nor changes
  the count.
- FAKE_CONTROLLER replaces ``commands.run``, ``shell.run`` and ``Workloads._stage``, so
  the eight labels measured today are all authored by the fake (``Synthetic <stage>``).
  The bound fails when host code the fake leaves real starts recording command steps of
  its own, when the synthetic stage path changes, or when command steps stop being
  recorded at all.
- FAKE_CONTROLLER lives in tests/framework/integration/test_qualification_execution.py,
  which later phases edit; its sha256 is pinned here, so changing it fails this module
  until the bound is re-measured (an owner decision). The fakes it imports
  (tests/framework/fakes/device.py, mcu.py, wifi.py) are not pinned: a change there is
  seen only through its effect on the count.
- It sees nothing of the real stage path; the bound there is
  tests/framework/unit/test_golden_command_labels.py, the primary one.

Raising the bound is an owner decision tied to the 1700-entry gate (D-10).
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from tests.framework.integration.test_qualification_execution import FAKE_CONTROLLER

REPO = Path(__file__).resolve().parents[3]

# sha256 of the FAKE_CONTROLLER source the count below was measured with.
FAKE_CONTROLLER_SHA256 = '1964210466542e384af541affa044d77226ff66cfb1811b10b5122792a8f6897'

# Measured on today's code: 8 distinct command steps, one per synthetic stage.
MIN_DISTINCT_COMMAND_LABELS = 8
MAX_DISTINCT_COMMAND_LABELS = 8
SYNTHETIC_STAGES = ('baseline', 'cpu', 'memory', 'storage', 'storage-removable', 'selftests', 'final-check',
                    'storage-after-reboot')


def steps(rows):
    """Every step in ``rows`` and all its nested steps."""
    for row in rows or ():
        yield row
        yield from steps(row.get('steps'))


def is_command(step):
    return any(parameter.get('name') == 'command' for parameter in step.get('parameters', []))


def test_fake_controller_is_the_measured_one():
    assert hashlib.sha256(FAKE_CONTROLLER.encode('utf-8')).hexdigest() == FAKE_CONTROLLER_SHA256


def test_fake_full_run_records_exactly_the_measured_distinct_command_labels(tmp_path):
    # allure-pytest is a pinned dependency; without it the run below fails, it is never skipped.
    output = tmp_path / 'results'
    env = {**os.environ, 'PYTHONPATH': os.pathsep.join([str(REPO / 'src'), str(REPO)])}
    proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, 'passed', str(output)],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-7000:]
    results = output / 'allure-results'
    rows = []
    documents = 0
    for path in sorted(results.rglob('*-result.json')):
        documents += 1
        rows.extend(steps(json.loads(path.read_text()).get('steps')))
    for path in sorted(results.rglob('*-container.json')):
        container = json.loads(path.read_text())
        for fixture in [*container.get('befores', []), *container.get('afters', [])]:
            rows.extend(steps(fixture.get('steps')))
    assert documents, 'the fake full run wrote no allure results'
    labels = sorted({row.get('name', '') for row in rows if is_command(row)})
    assert MIN_DISTINCT_COMMAND_LABELS <= len(labels) <= MAX_DISTINCT_COMMAND_LABELS, labels
    for stage in SYNTHETIC_STAGES:
        assert any(label.endswith('Synthetic ' + stage) for label in labels), (stage, labels)
