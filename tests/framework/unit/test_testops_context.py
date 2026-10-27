"""Caller workflow identity and TestOps job-run binding without network access."""
import io
import json
from unittest.mock import Mock

import pytest

from fone_testing.reporting.testops import context


@pytest.fixture
def environment():
    return {'GITHUB_API_URL': 'https://api.github.com',
            'GITHUB_REPOSITORY': 'flipperdevices/fo-system-testing',
            'GITHUB_RUN_ID': '100', 'GH_TOKEN': 'synthetic-read-token',
            'GITHUB_WORKFLOW_REF': 'flipperdevices/fo-system-testing/.github/workflows/nightly-linux.yml@main',
            'GITHUB_JOB': 'linux-nightly'}


def github_response(monkeypatch, document):
    opener = Mock(return_value=io.BytesIO(json.dumps(document).encode()))
    monkeypatch.setattr(context, 'urlopen', opener)
    return opener


@pytest.mark.parametrize('job_run_id', ['', '123'])
def test_caller_workflow_comes_from_run_api_not_reusable_workflow_or_job_name(monkeypatch, environment, job_run_id):
    environment.update(ALLURE_JOB_RUN_ID=job_run_id, ALLURE_USERNAME='test-user')
    opener = github_response(monkeypatch, {'id': 100, 'workflow_id': 650})
    assert context.github_context(environment) == {
        'job_uid': 'flipperdevices/fo-system-testing/actions/workflows/650',
        'job_run_id': job_run_id, 'username': 'test-user'}
    request = opener.call_args.args[0]
    assert request.full_url == 'https://api.github.com/repos/flipperdevices/fo-system-testing/actions/runs/100'
    assert request.get_header('Authorization') == 'Bearer synthetic-read-token'
    assert opener.call_args.kwargs['timeout'] == 30


@pytest.mark.parametrize('value', ['0', '-1', '12\nother=value', 'not-an-id'])
def test_invalid_trigger_id_is_rejected_before_api_access(monkeypatch, environment, value):
    opener = github_response(monkeypatch, {})
    environment['ALLURE_JOB_RUN_ID'] = value
    with pytest.raises(ValueError, match='ALLURE_JOB_RUN_ID'):
        context.github_context(environment)
    opener.assert_not_called()


@pytest.mark.parametrize('username', ['user\noutput=value', 'user\r', 'user\x00'])
def test_username_cannot_inject_github_outputs(monkeypatch, environment, username):
    opener = github_response(monkeypatch, {})
    environment['ALLURE_USERNAME'] = username
    with pytest.raises(ValueError, match='ALLURE_USERNAME'):
        context.github_context(environment)
    opener.assert_not_called()


@pytest.mark.parametrize('response', [{'id': 101, 'workflow_id': 650},
                                    {'id': 100, 'workflow_id': 0},
                                    {'id': 100, 'workflow_id': True}])
def test_wrong_or_incomplete_run_response_cannot_create_an_unbound_job(monkeypatch, environment, response):
    github_response(monkeypatch, response)
    with pytest.raises(ValueError):
        context.github_context(environment)


def test_github_failure_is_not_replaced_with_a_fabricated_workflow_uid(monkeypatch, environment):
    monkeypatch.setattr(context, 'urlopen', Mock(side_effect=TimeoutError('synthetic timeout')))
    with pytest.raises(TimeoutError):
        context.github_context(environment)


def test_context_cli_appends_validated_outputs(monkeypatch, tmp_path, environment):
    github_response(monkeypatch, {'id': 100, 'workflow_id': 650})
    output = tmp_path / 'outputs'
    output.write_text('existing=value\n', encoding='utf-8')
    for key, value in {**environment, 'GITHUB_OUTPUT': str(output),
                       'ALLURE_JOB_RUN_ID': '123', 'ALLURE_USERNAME': 'test-user'}.items():
        monkeypatch.setenv(key, value)
    context.main([])
    assert output.read_text(encoding='utf-8').splitlines() == [
        'existing=value', 'job_uid=flipperdevices/fo-system-testing/actions/workflows/650',
        'job_run_id=123', 'username=test-user']


def receipt(content, expected=''):
    return context.upload_receipt(content, endpoint='https://flipper.testops.cloud',
        project_id='397', job_uid='flipperdevices/fo-system-testing/actions/workflows/650',
        expected_job_run_id=expected)


@pytest.mark.parametrize('expected', ['', '123'])
def test_upload_records_actual_context_for_github_and_testops_runs(expected):
    observed = receipt('ALLURE_LAUNCH_URL="https://flipper.testops.cloud/launch/456"\n'
                       "ALLURE_JOB_RUN_ID='123'\n", expected)
    assert observed == {'project_id': 397, 'launch_url': 'https://flipper.testops.cloud/launch/456',
                        'job_uid': 'flipperdevices/fo-system-testing/actions/workflows/650', 'job_run_id': '123'}


def test_upload_into_a_different_job_run_is_an_error():
    with pytest.raises(ValueError, match='another job run'):
        receipt('ALLURE_LAUNCH_URL=https://flipper.testops.cloud/launch/456\nALLURE_JOB_RUN_ID=999\n', '123')


@pytest.mark.parametrize('url', ['https://other.test/launch/456',
                               'https://flipper.testops.cloud/launch/456?token=value',
                               'https://flipper.testops.cloud/launch/not-an-id'])
def test_invalid_launch_url_is_not_published(url):
    with pytest.raises(ValueError, match='launch URL'):
        receipt('ALLURE_LAUNCH_URL=' + url + '\nALLURE_JOB_RUN_ID=123\n')


def test_missing_uploaded_job_run_is_an_error():
    with pytest.raises(ValueError, match='job-run ID'):
        receipt('ALLURE_LAUNCH_URL=https://flipper.testops.cloud/launch/456\n')
