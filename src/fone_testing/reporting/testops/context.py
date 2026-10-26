"""Link a GitHub workflow run and a finalized upload to one TestOps job run."""
import argparse
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def positive_id(value, name):
    value = str(value)
    if not re.fullmatch(r'[1-9][0-9]*', value):
        raise ValueError('Invalid ' + name)
    return value


def github_context(environ):
    """Resolve the caller workflow, including runs of reusable workflows."""
    job_run_id = environ.get('ALLURE_JOB_RUN_ID', '')
    if job_run_id:
        positive_id(job_run_id, 'ALLURE_JOB_RUN_ID')
    username = environ.get('ALLURE_USERNAME', '')
    if len(username) > 256 or any(ord(char) < 32 or ord(char) == 127 for char in username):
        raise ValueError('Invalid ALLURE_USERNAME')
    repository = environ['GITHUB_REPOSITORY']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise ValueError('Invalid GITHUB_REPOSITORY')
    run_id = positive_id(environ['GITHUB_RUN_ID'], 'GITHUB_RUN_ID')
    api = environ['GITHUB_API_URL'].rstrip('/')
    parsed = urlsplit(api)
    if (parsed.scheme != 'https' or not parsed.netloc or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError('Invalid GITHUB_API_URL')
    token = environ.get('GH_TOKEN')
    if not token:
        raise ValueError('GitHub Actions read token is required')
    request = Request(api + '/repos/' + repository + '/actions/runs/' + run_id,
                      headers={'Authorization': 'Bearer ' + token,
                               'Accept': 'application/vnd.github+json'})
    with urlopen(request, timeout=30) as response:
        content = response.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ValueError('GitHub run response exceeds size limit')
    run = json.loads(content)
    if positive_id(run.get('id'), 'GitHub response run ID') != run_id:
        raise ValueError('GitHub response belongs to another run')
    workflow_id = positive_id(run.get('workflow_id'), 'GitHub workflow ID')
    return {'job_uid': repository + '/actions/workflows/' + workflow_id,
            'job_run_id': job_run_id, 'username': username}


def upload_receipt(content, *, endpoint, project_id, job_uid, expected_job_run_id=''):
    """Read allurectl output as data and verify the requested job-run binding."""
    values = dict(line.split('=', 1) for line in content.splitlines() if '=' in line)
    values = {key: value.strip().strip('\"\'') for key, value in values.items()}
    launch_url = values.get('ALLURE_LAUNCH_URL', '')
    parsed, server = urlsplit(launch_url), urlsplit(endpoint)
    if (parsed.scheme != 'https' or parsed.netloc != server.netloc
            or not re.fullmatch(r'/launch/[1-9][0-9]*', parsed.path)
            or parsed.query or parsed.fragment):
        raise ValueError('TestOps did not return a valid launch URL')
    job_run_id = positive_id(values.get('ALLURE_JOB_RUN_ID'), 'uploaded TestOps job-run ID')
    if expected_job_run_id and job_run_id != positive_id(expected_job_run_id, 'ALLURE_JOB_RUN_ID'):
        raise ValueError('TestOps upload belongs to another job run')
    return {'project_id': int(positive_id(project_id, 'TestOps project ID')),
            'launch_url': launch_url, 'job_uid': job_uid, 'job_run_id': job_run_id}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    context = github_context(os.environ)
    with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='utf-8') as stream:
        for name, value in context.items():
            stream.write(name + '=' + value + '\n')


if __name__ == '__main__':
    main()
