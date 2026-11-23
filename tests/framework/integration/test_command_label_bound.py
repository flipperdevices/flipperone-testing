"""PIN-06 (research pin test P-09): the secondary, weak bound on command labels of the fake full run.

The Nightly evidence archive holds one entry per distinct command label log and is
limited to 2048 entries. The primary bound is on the real stage path:
tests/framework/unit/test_golden_command_labels.py. This module is the weak second one:
it counts the distinct command steps the fake full run (FAKE_CONTROLLER, mode
``passed``) records and holds that count between the bounds measured today, with every
synthetic stage present.

What it can and cannot detect, honestly:

- A command step is a step carrying a ``command`` parameter (``Commands.record``), not a
  title prefix, so renaming the step titles (Phase 4, O3) neither empties nor changes
  the count.
- FAKE_CONTROLLER replaces ``commands.run``, ``shell.run``, ``Workloads._stage`` and other
  seams that Phases 4-6 move, so the labels it records are authored by the fake
  (``Synthetic <stage>``). The bound fails when host code the fake leaves real starts
  recording command steps of its own, when the synthetic stages change, or when command
  steps stop being recorded at all.
- FAKE_CONTROLLER itself (tests/framework/integration/test_qualification_execution.py)
  is not pinned: later phases must edit it as its seams move. An edit that changes the
  synthetic stages or the count fails here and is re-measured with the owner; an edit
  that keeps them passes.
- It sees nothing of the real stage path.

Raising the bound is an owner decision tied to the 1700-entry gate (D-10).
"""
import json
import os
from pathlib import Path
import subprocess
import sys

from tests.framework.integration.test_qualification_execution import FAKE_CONTROLLER

REPO = Path(__file__).resolve().parents[3]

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
    synthetic = {label.rsplit('Synthetic ', 1)[1] for label in labels if 'Synthetic ' in label}
    assert synthetic == set(SYNTHETIC_STAGES), labels
