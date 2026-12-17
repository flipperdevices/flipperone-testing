"""The smoke summary counts test outcomes without fixture/phase duplication."""
from argparse import Namespace
import json
import runpy

import pytest

from fone_testing.reporting.allure.ci_summary import report_links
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


ARTIFACT = 'https://github.com/example/tests/actions/runs/42/artifacts/123'


def test_crash_summary_uses_verified_publication_and_keeps_raw_data_out(tmp_path):
    crashes = [{'kind': 'UsageFault', 'test': 'test_ssh', 'version': 'rc3', 'recovered': True,
                'stack': 'PRIVATE STACK'},
               {'kind': 'MCU crash', 'test': 'bad`\n[link](https://bad.example)', 'version': 'Unknown',
                'recovered': False}]
    (tmp_path / 'audit.json').write_text(json.dumps({'mcu_crashes': crashes}))
    (tmp_path / 'publication.json').write_text(json.dumps({
        'status': 'published', 'report_url': 'https://qa.example/42/2/index.html',
        'evidence': [{'name': 'evidence-index.json', 'url': 'https://qa.example/42/2/files'},
                     {'name': 'run-evidence.zip', 'url': 'https://qa.example/42/2/zip'}]}))
    text = report_links(tmp_path, rendered=True, published=True, artifact_url=ARTIFACT)
    assert 'MCU crashes (2)' in text and '`UsageFault` · `test_ssh` · MCU `rc3`' in text
    assert 'DUT recovered' in text and 'DUT recovery failed' in text
    assert 'PRIVATE STACK' not in text and "bad' [link](https://bad.example)`" in text
    assert '[Diagnostics ZIP](https://qa.example/42/2/zip)' in text
    assert '[Evidence index](https://qa.example/42/2/files)' in text
    assert '[Allure report](https://qa.example/42/2/index.html)' in text
    assert text.count(ARTIFACT) == 1


def test_every_incident_links_to_its_own_verified_stack_even_after_the_tenth(tmp_path):
    crashes = [dict(kind='UsageFault', test=f'case-{i}', version='rc3') for i in range(1, 13)]
    evidence = [dict(name=f'mcu-crash-{i}.txt', url=f'https://qa.example/{i}.txt') for i in range(12, 0, -1)]
    (tmp_path / 'audit.json').write_text(json.dumps({'mcu_crashes': crashes}))
    (tmp_path / 'publication.json').write_text(json.dumps({
        'status': 'published', 'report_url': 'https://qa.example/report', 'evidence': evidence}))
    text = report_links(tmp_path, rendered=True, published=True, artifact_url=ARTIFACT)
    rows = [line for line in text.splitlines() if line.startswith('- ')]
    assert len(rows) == 12
    for i, row in enumerate(rows, 1):
        assert f'`case-{i}`' in row and f'[Stack trace](https://qa.example/{i}.txt)' in row


def test_partial_publication_keeps_only_the_github_artifact(tmp_path):
    (tmp_path / 'audit.json').write_text(json.dumps({'mcu_crashes': [{'kind': 'BusFault', 'version': 'Unknown'}]}))
    (tmp_path / 'publication.json').write_text(json.dumps({
        'status': 'failed', 'evidence': [{'name': 'run-evidence.zip', 'url': 'https://qa.example/partial'}]}))
    text = report_links(tmp_path, rendered=True, published=False, artifact_url=ARTIFACT)
    assert 'BusFault' in text and ARTIFACT in text and 'qa.example' not in text
    assert 'DUT recovered' not in text
    assert 'No diagnostic artifacts' in report_links(tmp_path, rendered=True, published=False, artifact_url='')


@pytest.mark.parametrize('rendered', [False, True])
def test_original_download_link_without_a_crash(tmp_path, rendered):
    if rendered:
        (tmp_path / 'audit.json').write_text('{"mcu_crashes":[]}')
    assert report_links(tmp_path, rendered=rendered, published=False, artifact_url=ARTIFACT) == (
        f'[Download report and sanitized evidence]({ARTIFACT})\n')
