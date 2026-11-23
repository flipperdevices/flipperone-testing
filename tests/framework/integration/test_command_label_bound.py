"""PIN-06 (research pin test P-09, weaker second bound): distinct command labels of the fake full run.

The Nightly evidence archive holds one entry per distinct command label log and is
limited to 2048 entries; a label that grows per run is found only at the end of a full
Nightly. This module bounds the distinct ``Command``/``Start background command`` steps
the fake full run (FAKE_CONTROLLER, mode ``passed``) records.

The limit is honest about what it sees: FAKE_CONTROLLER replaces ``commands.run``,
``shell.run`` and ``Workloads._stage``, so all eight labels measured today are authored
by the fake (``Synthetic <stage>``). This test fails only when host code the fake leaves
real starts recording command steps of its own, or when the synthetic stage path
changes. The bound on the real host path is tests/framework/unit/test_golden_command_labels.py
(plan 03-06). Raising the bound is an owner decision tied to the 1700-entry gate.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tests.framework.integration.test_qualification_execution import FAKE_CONTROLLER

REPO = Path(__file__).resolve().parents[3]

# Measured on today's code: 8 distinct labels in 12 command steps.
MAX_DISTINCT_COMMAND_LABELS = 8

PREFIXES = ('Command ', 'Start background command ')


def step_names(steps):
    """Names of every step in ``steps`` and all its nested steps."""
    for row in steps or ():
        yield row.get('name', '')
        yield from step_names(row.get('steps'))


def test_fake_full_run_records_at_most_eight_distinct_command_labels(tmp_path):
    if importlib.util.find_spec('allure_pytest') is None:
        pytest.skip('requires the pinned official allure-pytest adapter')
    output = tmp_path / 'results'
    env = {**os.environ, 'PYTHONPATH': os.pathsep.join([str(REPO / 'src'), str(REPO)])}
    proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, 'passed', str(output)],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-7000:]
    results = output / 'allure-results'
    names = set()
    documents = 0
    for path in sorted(results.rglob('*-result.json')):
        documents += 1
        names.update(step_names(json.loads(path.read_text()).get('steps')))
    for path in sorted(results.rglob('*-container.json')):
        container = json.loads(path.read_text())
        for fixture in [*container.get('befores', []), *container.get('afters', [])]:
            names.update(step_names(fixture.get('steps')))
    assert documents, 'the fake full run wrote no allure results'
    labels = sorted(name for name in names if name.startswith(PREFIXES))
    assert len(labels) <= MAX_DISTINCT_COMMAND_LABELS, labels
