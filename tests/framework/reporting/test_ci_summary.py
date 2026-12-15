"""The smoke summary counts test outcomes without fixture/phase duplication."""
from argparse import Namespace
import json
import runpy

import pytest

from fone_testing.runtime.paths import PROJECT_ROOT


summary = runpy.run_path(str(PROJECT_ROOT / 'tools/pr_linux_smoke.py'))['summary']


def test_native_counts_include_failures_and_ignore_fixture_and_phase_counters(tmp_path):
    results = tmp_path / 'results/allure-results'
    results.mkdir(parents=True)
    for index, status in enumerate(('passed', 'passed', 'failed', 'broken', 'skipped', None)):
        (results / f'{index}-result.json').write_text(json.dumps({'status': status}))
    (results / 'fixture-container.json').write_text('{"afters":[{"status":"broken"}]}')
    (results / 'fone-run.json').write_text('{"counts":{"passed":99,"errors":99}}')
    output = tmp_path / 'summary.md'
    output.write_text('Existing summary\n\n')

    summary(Namespace(results=results.parent, output=output, test_outcome='failure'))

    text = output.read_text()
    assert text.startswith('Existing summary\n\n')
    assert 'Test step: **failure**' in text
    assert '| 6 | 2 | 1 | 1 | 1 | 1 |' in text


@pytest.mark.parametrize('test_outcome', ['skipped', 'cancelled', 'failure'])
def test_no_results_reports_zero_without_creating_a_fake_test(tmp_path, test_outcome):
    output = tmp_path / 'summary.md'
    summary(Namespace(results=tmp_path / 'missing', output=output, test_outcome=test_outcome))
    text = output.read_text()
    assert f'Test step: **{test_outcome}**' in text
    assert '| 0 | 0 | 0 | 0 | 0 | 0 |' in text
    assert 'No test results were collected' in text
