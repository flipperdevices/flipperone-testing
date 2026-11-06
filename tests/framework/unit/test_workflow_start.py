"""Queue/preparation time must not permit an unbounded hardware qualification."""
import io
import json
from datetime import datetime
from unittest.mock import Mock

import pytest

from fone_testing.execution.workflow_start import qualification_budget
from fone_testing.execution import workflow_start


def test_preparation_does_not_consume_the_two_hour_qualification_window():
    assert qualification_budget(1000, 1000 + 30 * 60) == 120 * 60


def test_long_queue_reduces_window_to_global_cutoff():
    assert qualification_budget(1000, 1000 + 35 * 60) == 115 * 60
    assert qualification_budget(1000, 1000 + 40 * 60) == 110 * 60


@pytest.mark.parametrize("now", [1000 - 61, 1000 + 41 * 60])
def test_rejects_invalid_clock_or_insufficient_budget_before_install(now):
    with pytest.raises(ValueError):
        qualification_budget(1000, now)


@pytest.mark.parametrize('elapsed,accepted', [(5 * 60, True), (41 * 60, False)])
def test_delayed_rerun_uses_its_own_attempt_but_still_counts_queue_time(
        tmp_path, monkeypatch, elapsed, accepted):
    monkeypatch.chdir(tmp_path)
    for key, value in {'GITHUB_API_URL': 'https://api.github.com',
                       'GITHUB_REPOSITORY': 'flipperdevices/fo-system-testing',
                       'GITHUB_RUN_ID': '100', 'GITHUB_RUN_ATTEMPT': '2',
                       'API_TOKEN': 'synthetic-token', 'RUNNER_TEMP': str(tmp_path)}.items():
        monkeypatch.setenv(key, value)
    # The first run was hours earlier; only the requested attempt's time applies.
    created = '2026-10-27T09:13:49Z'
    started = datetime.fromisoformat(created.replace('Z', '+00:00')).timestamp()
    response = {'id': 100, 'run_attempt': 2, 'created_at': created,
                'html_url': 'https://github.com/flipperdevices/fo-system-testing/actions/runs/100'}
    opener = Mock(return_value=io.BytesIO(json.dumps(response).encode()))
    monkeypatch.setattr(workflow_start, 'urlopen', opener)
    monkeypatch.setattr(workflow_start.time, 'time', lambda: started + elapsed)
    if accepted:
        workflow_start.main()
        assert (tmp_path / 'nightly-timeout').read_text() == '7200'
    else:
        with pytest.raises(SystemExit, match='Less than 110 minutes'):
            workflow_start.main()
        assert not (tmp_path / 'nightly-timeout').exists()
    assert opener.call_args.args[0].full_url.endswith('/actions/runs/100/attempts/2')
    origin = json.loads((tmp_path / 'test-results/run-origin.json').read_text())
    assert origin['attempt'] == 2
    assert origin['created_at'] == created
    assert origin['qualification_cutoff'] == started + 150 * 60


def test_wrong_attempt_response_is_rejected(monkeypatch):
    for key, value in {'GITHUB_API_URL': 'https://api.github.com',
                       'GITHUB_REPOSITORY': 'flipperdevices/fo-system-testing',
                       'GITHUB_RUN_ID': '100', 'GITHUB_RUN_ATTEMPT': '2',
                       'API_TOKEN': 'synthetic-token'}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(workflow_start, 'urlopen',
                        Mock(return_value=io.BytesIO(b'{"id": 100, "run_attempt": 1}')))
    with pytest.raises(ValueError, match='another workflow attempt'):
        workflow_start.main()
