"""External MCU requests cannot select another build or bypass image checks."""
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

import pytest

from fone_testing.execution.qualification import Suite
from fone_testing.runtime.errors import Failure

SPEC = importlib.util.spec_from_file_location('pr_mcu_smoke', Path(__file__).parents[3] / 'tools/pr_mcu_smoke.py')
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


@pytest.fixture
def smoke_request():
    base = smoke.FIRMWARE_BASE + 'ssecsd/pr99/'
    suffix = 'ssecsd_pr99-24112026-aaaaaaaa.uf2'
    return {'schema': 2, 'request_id': 'mcu-123-2', 'run_id': 123, 'run_attempt': 2,
        'pr_number': 99, 'firmware_commit': 'a'*40, 'source_sha': 'b'*40,
        'uf2_url': base + 'flipper-one-mcu-f2-firmware-' + suffix,
        'table_url': base + 'flipper-one-mcu-partition-table-' + suffix,
        'uf2_sha256': 'c'*64, 'table_sha256': 'd'*64, 'uf2_size': 512, 'table_size': 512,
        'linux_build_number': 137, 'linux_channel': 'release-candidate'}


@pytest.mark.parametrize('field,value', [('run_id', True), ('uf2_size', 0), ('request_id', 'mcu-123-1'),
    ('firmware_commit', 'a'*8), ('uf2_sha256', 'a'*63), ('uf2_url', 'https://other.invalid/image.uf2'),
    ('uf2_url', smoke.FIRMWARE_BASE + '../evil.uf2'), ('linux_build_number', ''),
    ('linux_channel', 'latest')])
def test_request_rejects_ambiguous_identity(smoke_request, field, value):
    smoke_request[field] = value
    with pytest.raises(ValueError):
        smoke.validate_request(smoke_request)


HASHES = ('uf2_sha256', 'table_sha256', 'uf2_size', 'table_size')


def test_schema_3_request_carries_no_image_hashes(smoke_request):
    smoke_request['schema'] = 3
    for field in HASHES:
        del smoke_request[field]
    assert smoke.validate_request(smoke_request) is smoke_request
    smoke_request['schema'] = 2
    with pytest.raises(ValueError):
        smoke.validate_request(smoke_request)


@pytest.fixture
def source(smoke_request):
    return {
        '/actions/runs/123': {'event': 'pull_request', 'path': '.github/workflows/build.yml',
                             'head_sha': 'a'*40, 'run_attempt': 2},
        '/pulls/99': {'state': 'open', 'head': {'sha': 'a'*40, 'ref': 'ssecsd/pr99',
                                               'repo': {'full_name': smoke.SOURCE}}},
        '/actions/runs/123/attempts/2/jobs?per_page=100': {'jobs': [{'name': 'publish', 'conclusion': 'success'}]},
    }


def test_source_must_be_the_current_internal_pr_and_successful_publication(smoke_request, source):
    smoke.verify_source(smoke_request, source.__getitem__)
    mutations = [('/actions/runs/123', 'event', 'push'), ('/actions/runs/123', 'run_attempt', 1),
                 ('/actions/runs/123', 'head_sha', 'e'*40)]
    for path, key, value in mutations:
        bad = copy.deepcopy(source)
        bad[path][key] = value
        with pytest.raises(ValueError):
            smoke.verify_source(smoke_request, bad.__getitem__)
    for field, value in [('sha', 'f'*40), ('repo', {'full_name': 'someone/fork'}), ('ref', 'other-branch')]:
        bad = copy.deepcopy(source)
        bad['/pulls/99']['head'][field] = value
        with pytest.raises(ValueError):
            smoke.verify_source(smoke_request, bad.__getitem__)
    source['/actions/runs/123/attempts/2/jobs?per_page=100']['jobs'][0]['conclusion'] = 'failure'
    with pytest.raises(ValueError, match='publication'):
        smoke.verify_source(smoke_request, source.__getitem__)


@pytest.mark.parametrize('replacement', [('f2-firmware', 'f1-firmware'), ('aaaaaaaa.uf2', 'bbbbbbbb.uf2')])
def test_source_rejects_a_different_target_or_commit_url(smoke_request, source, replacement):
    smoke_request['uf2_url'] = smoke_request['uf2_url'].replace(*replacement)
    with pytest.raises(ValueError, match='URL'):
        smoke.verify_source(smoke_request, source.__getitem__)


def test_request_accepts_an_artifact_name(smoke_request):
    smoke_request['artifact'] = 'mcu-f2-firmware'
    assert smoke.validate_request(smoke_request) is smoke_request


@pytest.mark.parametrize('artifact', ['', '../evil', 'mcu/f2', 'a' * 101, 7])
def test_request_rejects_an_artifact_name_that_is_not_a_name(smoke_request, artifact):
    smoke_request['artifact'] = artifact
    with pytest.raises(ValueError, match='artifact'):
        smoke.validate_request(smoke_request)


ARTIFACT_PATH = '/actions/runs/123/artifacts?per_page=100'


def test_source_accepts_the_named_artifact_instead_of_the_publication(smoke_request, source):
    smoke_request['artifact'] = 'mcu-f2-firmware'
    source['/actions/runs/123/attempts/2/jobs?per_page=100']['jobs'][0]['conclusion'] = 'failure'
    artifact = {'id': 7, 'name': 'mcu-f2-firmware', 'expired': False}
    source[ARTIFACT_PATH] = {'artifacts': [artifact]}
    assert smoke.verify_source(smoke_request, source.__getitem__) == artifact  # No publication needed.
    for artifacts in ([], [{'id': 7, 'name': 'mcu-f2-firmware', 'expired': True}],
                      [{'id': 7, 'name': 'mcu-f1-firmware', 'expired': False}]):
        bad = copy.deepcopy(source)
        bad[ARTIFACT_PATH] = {'artifacts': artifacts}
        with pytest.raises(ValueError, match='artifact'):
            smoke.verify_source(smoke_request, bad.__getitem__)


def artifact_archive(smoke_request, firmware, table, components=None, build=None):
    uf2, table_name = (smoke_request[field + '_url'].rsplit('/', 1)[-1] for field in ('uf2', 'table'))
    names = {'firmware_uf2': uf2, 'partition_table': table_name, 'firmware_bin': 'flipper-one-mcu-f2-firmware-x.bin'}
    names.update(components or {})
    manifest = {'target': 'f2', 'variant': 'firmware', 'suffix': 'x', 'components': names}
    if build is not None:
        manifest['schema'], manifest['build'] = 2, build
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as bundle:
        bundle.writestr('manifest.json', json.dumps(manifest))
        bundle.writestr(uf2, firmware)
        bundle.writestr(table_name, table)
    return buffer.getvalue()


def fake_github(monkeypatch, payload):
    calls = []

    class FakeGitHub:
        def __init__(self, repository, token):
            assert repository == smoke.SOURCE and token == 'token'

        def get(self, path, *, archive=False):
            calls.append((path, archive))
            return payload if archive else {'artifacts': [{'id': 7, 'name': 'mcu-f2-firmware'}]}

    monkeypatch.setattr(smoke, 'GitHub', FakeGitHub)
    monkeypatch.setenv('MCU_PR_TEST_TOKEN', 'token')
    return calls


def test_artifact_must_carry_the_requested_uf2(smoke_request, monkeypatch):
    payload = artifact_archive(smoke_request, b'firmware', b'table', {'firmware_uf2': 'another.uf2'})
    fake_github(monkeypatch, payload)
    with pytest.raises(ValueError, match='does not match the requested UF2'):
        smoke.artifact_image(smoke_request, {'id': 7})


IDENTITY = {'commit': 'aaaaaaa', 'branch': 'ssecsd/pr99', 'version': 'x', 'dirty': False, 'date': '2026-12-04'}


def test_artifact_declares_the_commit_it_was_built_from(smoke_request, monkeypatch):
    payload = artifact_archive(smoke_request, b'firmware', b'table', build=IDENTITY)
    fake_github(monkeypatch, payload)

    _, commit = smoke.artifact_image(smoke_request, {'id': 7})

    assert commit == 'aaaaaaa'


@pytest.mark.parametrize('build,match', [
    ({**IDENTITY, 'commit': 'bbbbbbb'}, 'declares bbbbbbb, not a prefix of'),
    ({**IDENTITY, 'commit': 'aaaaaa'}, "declares 'aaaaaa' as its commit"),
    ({**IDENTITY, 'commit': 'not-a-hash'}, "declares 'not-a-hash' as its commit"),
    ({**IDENTITY, 'dirty': True}, 'built from a modified tree'),
    ({**IDENTITY, 'dirty': None}, 'built from a modified tree'),
    ('aaaaaaa', 'states no build identity'),
])
def test_artifact_must_be_the_build_of_the_pinned_commit(smoke_request, monkeypatch, build, match):
    payload = artifact_archive(smoke_request, b'firmware', b'table', build=build)
    fake_github(monkeypatch, payload)

    with pytest.raises(ValueError, match=match):
        smoke.artifact_image(smoke_request, {'id': 7})


@pytest.mark.parametrize('manifest', [
    {'target': 'f2', 'variant': 'firmware', 'suffix': 'x'},
    {'schema': 1, 'target': 'f2', 'variant': 'firmware', 'suffix': 'x', 'build': IDENTITY},
    {'schema': '2', 'target': 'f2', 'variant': 'firmware', 'suffix': 'x', 'build': IDENTITY},
])
def test_artifact_without_a_stated_identity_is_still_accepted(smoke_request, manifest):
    # Firmware from before the contract states no identity, so the image is searched instead.
    assert smoke.declared_commit(manifest, 'a'*40) is None


@pytest.mark.parametrize('legacy_table', [True, False])
def test_pr_preparation_fetches_only_the_original_firmware(smoke_request, tmp_path, monkeypatch, legacy_table):
    smoke_request.update(schema=3, linux_build_number=None, linux_channel='nightly')
    for key in HASHES:
        smoke_request.pop(key)
    if not legacy_table:
        del smoke_request['table_url']
    monkeypatch.setattr(smoke, 'verify_source', lambda value: None)
    body = bytes(32) + b'aaaaaaa' + bytes(473)
    download = Mock(return_value=io.BytesIO(body))
    monkeypatch.setattr(smoke, 'urlopen', download)
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary'))
    output = tmp_path / 'candidate'
    smoke.prepare(smoke_request, output)
    download.assert_called_once_with(smoke_request['uf2_url'], timeout=60)
    assert (output / smoke.mcu.FIRMWARE_NAME).read_bytes() == body


def test_schema_2_mismatched_firmware_fails_before_linux_download(smoke_request, tmp_path, monkeypatch):
    monkeypatch.setattr(smoke, 'verify_source', lambda value: None)
    monkeypatch.setattr(smoke, 'urlopen', lambda *args, **kwargs: io.BytesIO(bytes(512)))
    with pytest.raises(ValueError, match='size/SHA-256 mismatch'):
        smoke.prepare(smoke_request, tmp_path / 'candidate')
    assert not list(tmp_path.iterdir())


def test_mcu_profile_rejects_an_unpinned_linux_baseline(tmp_path):
    (tmp_path / 'candidate.json').write_text(json.dumps({'mcu': {}}))
    (tmp_path / 'provenance.json').write_text('{}')
    suite = Suite(SimpleNamespace(output=tmp_path / 'output', candidate_dir=tmp_path,
                                  started_at=None, timeout_seconds=60, profile='qualification-mcu'))
    with pytest.raises(Failure, match='pinned Linux'):
        suite.load_candidate()


@pytest.mark.parametrize('profile,accepted', [('qualification-mcu-system', True), ('qualification-mcu-units', True),
                                              ('qualification', False)])
def test_only_an_mcu_pr_run_may_use_the_installed_linux(tmp_path, profile, accepted):
    (tmp_path / 'candidate.json').write_text(json.dumps({'mcu': {}}))
    (tmp_path / 'provenance.json').write_text(json.dumps({'mcu_pr': {'pr_number': 99}}))
    suite = Suite(SimpleNamespace(output=tmp_path / 'output', candidate_dir=tmp_path,
                                  started_at=None, timeout_seconds=60, profile=profile))
    if not accepted:
        with pytest.raises(Failure, match='pinned Linux'):
            suite.load_candidate()
        return
    suite.load_candidate()
    assert suite.expected is None  # Read from the stand by the installation.


def test_prepared_results_cannot_be_reused_by_the_system_phase():
    from fone_testing.execution.nightly import main
    with pytest.raises(SystemExit) as error:
        main(['--candidate-dir', '/tmp/candidate', '--profile', 'qualification-mcu-system',
              '--prepared-dir', '/tmp/system-results'])
    assert error.value.code == 2


def test_receipt_returns_both_test_step_outcomes(smoke_request, tmp_path, monkeypatch):
    monkeypatch.setenv('GITHUB_RUN_ID', '789')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '3')
    client = Mock()
    monkeypatch.setattr(smoke.publication, 'make_client', lambda region: client)
    verify = Mock()
    monkeypatch.setattr(smoke.publication, 'verify_public', verify)
    monkeypatch.setenv('TEST_OUTCOME', 'failure')
    monkeypatch.setenv('SYSTEM_OUTCOME', 'success')
    monkeypatch.setenv('UNITS_OUTCOME', 'failure')
    smoke.receipt(smoke_request, tmp_path / 'result.json')
    value = json.loads((tmp_path / 'result.json').read_text())
    assert value['system_outcome'] == 'success'
    assert value['units_outcome'] == value['test_outcome'] == 'failure'
    assert value['request_id'] == smoke_request['request_id']
    assert value['run_attempt'] == 3 and value['uf2_sha256'] == smoke_request['uf2_sha256']
    assert value['schema'] == 2
    uploaded = client.put_object.call_args.kwargs
    assert uploaded['Key'].endswith('/pr-mcu-smoke/789/3/mcu-smoke-result.json')
    assert uploaded['ContentType'] == 'application/json' and uploaded['IfNoneMatch'] == '*'
    assert json.loads(uploaded['Body']) == value
    verify.assert_called_once()
    assert verify.call_args.args[0].endswith('/pr-mcu-smoke/789/3/mcu-smoke-result.json')
    smoke_request['schema'] = 3
    for field in HASHES:
        del smoke_request[field]
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '4')
    smoke.receipt(smoke_request, tmp_path / 'result.json')
    value = json.loads((tmp_path / 'result.json').read_text())
    assert value['schema'] == 3 and not set(HASHES) & set(value)
