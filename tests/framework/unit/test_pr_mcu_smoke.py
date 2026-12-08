"""External MCU requests cannot select another build or bypass image checks."""
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from tests.product.controls import interconnect_agent as agent
from fone_testing.execution.qualification import Suite
from fone_testing.runtime.errors import Failure
from tests.framework.unit.test_mcu_contracts import conversion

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


def test_artifact_must_carry_the_requested_images(smoke_request, monkeypatch):
    for components in ({'firmware_uf2': 'another.uf2'}, {'partition_table': 'another.uf2'}):
        payload = artifact_archive(smoke_request, b'firmware', b'table', components)
        fake_github(monkeypatch, payload)
        with pytest.raises(ValueError, match='does not match the requested images'):
            smoke.artifact_images(smoke_request, {'id': 7})


IDENTITY = {'commit': 'aaaaaaa', 'branch': 'ssecsd/pr99', 'version': 'x', 'dirty': False, 'date': '2026-12-04'}


def test_artifact_declares_the_commit_it_was_built_from(smoke_request, monkeypatch):
    payload = artifact_archive(smoke_request, b'firmware', b'table', build=IDENTITY)
    fake_github(monkeypatch, payload)

    _, commit = smoke.artifact_images(smoke_request, {'id': 7})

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
        smoke.artifact_images(smoke_request, {'id': 7})


@pytest.mark.parametrize('manifest', [
    {'target': 'f2', 'variant': 'firmware', 'suffix': 'x'},
    {'schema': 1, 'target': 'f2', 'variant': 'firmware', 'suffix': 'x', 'build': IDENTITY},
    {'schema': '2', 'target': 'f2', 'variant': 'firmware', 'suffix': 'x', 'build': IDENTITY},
])
def test_artifact_without_a_stated_identity_is_still_accepted(smoke_request, manifest):
    # Firmware from before the contract states no identity, so the image is searched instead.
    assert smoke.declared_commit(manifest, 'a'*40) is None


def test_preparation_pins_the_images_from_the_artifact(smoke_request, tmp_path, monkeypatch, conversion):
    # The declared commit is not in the image, so preparing only succeeds by reading the
    # manifest: reverting to the image scan fails here.
    smoke_request.update(schema=3, artifact='mcu-f2-firmware', linux_build_number=None, linux_channel='nightly',
                         firmware_commit='b'*40)
    for field in HASHES:
        del smoke_request[field]
    selected, images, _, _ = conversion
    calls = fake_github(monkeypatch, artifact_archive(smoke_request, images['firmware'], images['table'],
                                                      build={**IDENTITY, 'commit': 'bbbbbbb'}))
    monkeypatch.setattr(smoke, 'verify_source', lambda value: {'id': 7, 'name': value['artifact']})
    monkeypatch.setattr(smoke, 'urlopen', lambda *args, **kwargs: pytest.fail('Fetched from the update server'))
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary'))

    smoke.prepare(smoke_request, tmp_path / 'candidate')

    assert calls == [('actions/artifacts/7/zip', True)]
    provenance = json.loads((tmp_path / 'candidate/provenance.json').read_text())
    assert provenance['mcu']['firmware']['sha256'] == hashlib.sha256(images['firmware']).hexdigest()
    assert provenance['mcu']['partition_table']['sha256'] == hashlib.sha256(images['table']).hexdigest()
    prepared = json.loads((tmp_path / 'candidate/candidate.json').read_text())
    assert prepared['mcu']['expect']['rp2350_firmware_commit'] == 'bbbbbbb'


@pytest.mark.parametrize('schema,build,channel', [(2, 137, 'release-candidate'), (3, 137, 'release-candidate'),
                                                  (3, None, 'nightly')])
def test_pr_preparation_uses_exact_s3_uf2_and_pinned_linux(smoke_request, tmp_path, monkeypatch, conversion,
                                                           schema, build, channel):
    smoke_request.update(schema=schema, linux_build_number=build, linux_channel=channel)
    selected, images, _, _ = conversion
    data = {smoke_request['uf2_url']: images['firmware'], smoke_request['table_url']: images['table']}
    for field in ('uf2', 'table'):
        body = data[smoke_request[field + '_url']]
        smoke_request[field + '_sha256'] = hashlib.sha256(body).hexdigest()
        smoke_request[field + '_size'] = len(body)
    if schema == 3:
        for field in HASHES:
            del smoke_request[field]
    monkeypatch.setattr(smoke, 'verify_source', lambda value: None)
    downloads = []
    def open_url(url, timeout):
        assert isinstance(url, str) and timeout == 60  # No API token on public downloads.
        downloads.append(url)
        return io.BytesIO(data[url])
    monkeypatch.setattr(smoke, 'urlopen', open_url)
    expected = {'schema': 1, 'hardware': 'flipper-one',
                'linux': {'sha256': 'f'*64, 'expect': {'BUILD_ID': '1371', 'kernel': 'kernel', 'profile': 'Desktop'}}}
    def resolve(client, build, **kwargs):
        assert build == 137 and kwargs == {'channel': channel}  # Never the latest build implicitly.
        return copy.deepcopy(expected), {'archive': {'verified_local': False}}
    monkeypatch.setattr(smoke.candidates, 'resolve', resolve)
    monkeypatch.setattr(smoke.candidates, 'download_archive', lambda archive, output: (output / 'bundle.tar.zst').write_bytes(b'linux'))
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary'))
    smoke.prepare(smoke_request, tmp_path / 'candidate')
    candidate = json.loads((tmp_path / 'candidate/candidate.json').read_text())
    provenance = json.loads((tmp_path / 'candidate/provenance.json').read_text())
    if build is None:
        # Only the MCU is written; the stand keeps the Linux it already has.
        assert set(candidate) == {'schema', 'hardware', 'mcu'} and 'archive' not in provenance
        assert not (tmp_path / 'candidate/bundle.tar.zst').exists()
        assert 'not written' in (tmp_path / 'summary').read_text()
    else:
        assert candidate['linux'] == expected['linux']
    assert provenance['mcu_pr']['pr_number'] == 99
    assert candidate['mcu']['expect']['rp2350_firmware_commit'] == 'aaaaaaa'
    assert provenance['mcu']['firmware']['url'] == smoke_request['uf2_url']
    assert downloads == [smoke_request['uf2_url'], smoke_request['table_url']]
    assert provenance['mcu']['firmware']['sha256'] == hashlib.sha256(images['firmware']).hexdigest()
    if schema == 3:
        assert not set(HASHES) & set(smoke_request)  # The caller's request is left as sent.
        data[smoke_request['table_url']] = b'another table'
        with pytest.raises(ValueError, match='Unqualified MCU partition table'):
            smoke.prepare(smoke_request, tmp_path / 'bad-candidate')
        return
    smoke_request['uf2_sha256'] = 'f'*64
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        smoke.prepare(smoke_request, tmp_path / 'bad-candidate')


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


LINUX = {'BUILD_ID': '1371', 'kernel': 'kernel', 'profile': 'Desktop'}


def mcu_only_preparation(tmp_path):
    candidate = {'schema': 1, 'hardware': 'flipper-one',
                 'mcu': {'format': 'uf2', 'sha256': 'a'*64, 'expect': {'rp2350_firmware_commit': 'aaaaaaa'}}}
    prepared = {'ok': True, 'report': {'ok': True, 'state': 'linux', 'manifest': candidate,
        'steps': [{'name': 'flash-mcu', 'result': {'verified': True, 'sha256': 'a'*64}}],
        'versions': {'mcu': {'rp2350_firmware_commit': 'aaaaaaa'}, 'linux': dict(LINUX)}}}
    initial = {'report': {'versions': {'linux': {**LINUX, 'BUILD_GIT': 'ignored'}}}}
    for name, value in (('prepared.json', prepared), ('initial.json', initial), ('lease-summary.json', {'lease': 'L1'})):
        (tmp_path / name).write_text(json.dumps(value))
    return candidate, prepared, initial


def test_mcu_only_preparation_keeps_the_installed_linux(tmp_path):
    from tests.product.firmware.preparation import verified_preparation
    candidate, prepared, initial = mcu_only_preparation(tmp_path)
    assert verified_preparation(candidate, tmp_path, {'lease': 'L1'})[0] == initial
    for change in (lambda: prepared['report']['versions']['linux'].update(BUILD_ID='1372'),
                   lambda: prepared['report'].update(state='mcu'),
                   lambda: prepared['report']['steps'].append({'name': 'flash-linux', 'result': {}}),
                   lambda: prepared['report']['steps'][0]['result'].update(verified=False)):
        candidate, prepared, initial = mcu_only_preparation(tmp_path)
        change()
        (tmp_path / 'prepared.json').write_text(json.dumps(prepared))
        with pytest.raises(AssertionError):
            verified_preparation(candidate, tmp_path, {'lease': 'L1'})
    candidate, prepared, initial = mcu_only_preparation(tmp_path)
    del initial['report']['versions']['linux']['kernel']
    (tmp_path / 'initial.json').write_text(json.dumps(initial))
    with pytest.raises(Failure, match='installed Linux'):
        verified_preparation(candidate, tmp_path, {'lease': 'L1'})


def led_tree(tmp_path):
    device = tmp_path / '0-0069'
    cell = device / 'flipper-one-leds.0.auto'
    cell.mkdir(parents=True)
    (cell / 'driver').symlink_to(tmp_path / 'flipper-one-leds')
    led = tmp_path / 'led'
    led.mkdir()
    (led / 'device').symlink_to(cell)
    for name, value in {'multi_index': 'red green blue', 'multi_intensity': '10 20 30',
                         'brightness': '40', 'trigger': '[none]'}.items():
        (led / name).write_text(value)
    return device, led


def test_led_observes_real_register_values_and_restores_even_on_failed_read(tmp_path):
    device, led = led_tree(tmp_path)
    calls = []
    def read(device, register):
        calls.append(register)
        if len(calls) == 1:
            return 123
        if len(calls) == 3:
            raise OSError('bus failed after the first write')
        return 0
    with pytest.raises(OSError, match='bus failed'):
        agent.control_led(device, led, read)
    assert (led / 'brightness').read_text() == '40'
    assert (led / 'multi_intensity').read_text() == '10 20 30'
    assert (led / 'trigger').read_text() == 'none'
    assert calls == [0x0310] * 3


def test_bus_read_is_one_combined_transaction_with_the_protocol_byte_order(monkeypatch):
    from unittest.mock import mock_open
    monkeypatch.setattr('builtins.open', mock_open())
    def ioctl(stream, operation, transfer):
        assert operation == 0x0707 and transfer.nmsgs == 2
        first, second = transfer.msgs[0], transfer.msgs[1]
        assert first.addr == second.addr == 0x69
        assert first.flags == 0 and second.flags == 1
        assert bytes(first.buf[:first.len]) == b'\x00\x80'
        second.buf[0], second.buf[1] = 1, 0
        return 2
    monkeypatch.setattr(agent.fcntl, 'ioctl', ioctl)
    assert agent.read_register(Path('0-0069'), 0x0080) == 1
    with pytest.raises(ValueError, match='allowlist'):
        agent.read_register(Path('0-0069'), 0x0100)


def test_interconnect_never_sends_a_bus_command_to_a_different_linux_image(tmp_path):
    from unittest.mock import Mock
    from fone_testing.platforms.linux.client import LinuxIdentity
    suite = Suite(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=60))
    suite.expected = {'BUILD_ID': 'pinned', 'kernel': 'kernel', 'profile': 'Desktop'}
    suite.dut.linux.identity = Mock(return_value=LinuxIdentity('other', 'kernel', 'Desktop', 'aarch64', 'boot'))
    suite.dut.mcu.identity = Mock()
    suite.resources.shell.run = Mock()
    from tests.device_fixtures import verify_candidate_pair
    from unittest.mock import MagicMock
    with pytest.raises(AssertionError):
        verify_candidate_pair(suite, 'led', MagicMock())
    suite.resources.shell.run.assert_not_called()
    suite.dut.mcu.identity.assert_not_called()


def test_external_report_uses_the_full_mcu_profile_with_separate_suite():
    from unittest.mock import patch
    from fone_testing.execution.nightly import main
    with patch('fone_testing.reporting.allure.run.main', return_value=0) as run:
        assert main(['--candidate-dir', '/tmp/candidate', '--profile', 'qualification-mcu',
                     '--report-suite', 'pr-mcu-smoke', '--no-html']) == 0
    options = run.call_args.args[0]
    assert options[options.index('--suite') + 1] == 'pr-mcu-smoke'
    assert options[options.index('--fone-profile') + 1] == 'qualification-mcu'
    assert '--full-profile' in options


def test_units_entrypoint_forwards_same_lease_preparation_and_a_separate_result_directory():
    from unittest.mock import patch
    from fone_testing.execution.nightly import main
    with patch('fone_testing.reporting.allure.run.main', return_value=0) as run:
        assert main(['--candidate-dir', '/tmp/candidate', '--profile', 'qualification-mcu-units',
                     '--prepared-dir', '/tmp/system-results', '--output', '/tmp/units-results',
                     '--no-html']) == 0
    options = run.call_args.args[0]
    assert options[options.index('--nightly-prepared-dir') + 1] == str(Path('/tmp/system-results').resolve())
    assert options[options.index('--results') + 1] == str(Path('/tmp/units-results').resolve())
    with pytest.raises(SystemExit):
        main(['--candidate-dir', '/tmp/candidate', '--profile', 'qualification-mcu-system',
              '--prepared-dir', '/tmp/system-results'])


def test_receipt_returns_both_test_step_outcomes(smoke_request, tmp_path, monkeypatch):
    monkeypatch.setenv('GITHUB_RUN_ID', '789')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '3')
    from unittest.mock import Mock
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
    assert value['run_attempt'] == 3 and value['table_sha256'] == smoke_request['table_sha256']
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


def test_led_success_checks_both_mcu_values_and_restores_the_register(tmp_path, monkeypatch):
    device, led = led_tree(tmp_path)
    original_write = Path.write_text
    def write(path, value, *args, **kwargs):
        if path == led / 'trigger':
            value = '[' + value + ']'
        return original_write(path, value, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', write)
    values = iter([123, 0, 0xf800, 123])
    observed = agent.control_led(device, led, lambda *args: next(values))
    assert observed == {'register_values': [0, 0xf800], 'restored': True}
    assert (led / 'brightness').read_text() == '40'
    assert (led / 'multi_intensity').read_text() == '10 20 30'


def test_led_readback_waits_for_the_kernel_workqueue_without_weakening_the_value(monkeypatch):
    clock = [0.0]
    sleeps = []
    monkeypatch.setattr(agent.time, 'monotonic', lambda: clock[0])
    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds
    monkeypatch.setattr(agent.time, 'sleep', sleep)
    replies = iter([0, 0, 0xf800])
    assert agent.wait_register(Path('0-0069'), 0xf800, lambda *args: next(replies)) == 0xf800
    assert len(sleeps) == 2
    clock[0] = 0
    with pytest.raises(RuntimeError, match='did not reach 0xf800'):
        agent.wait_register(Path('0-0069'), 0xf800, lambda *args: 0, timeout=0.03)


def test_led_timeout_still_restores_every_original_attribute(tmp_path, monkeypatch):
    _, led = led_tree(tmp_path)
    device = tmp_path / '0-0069'
    clock = [0.0]
    monkeypatch.setattr(agent.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(agent.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    with pytest.raises(RuntimeError, match='did not reach 0xf800'):
        agent.control_led(device, led, lambda *args: 0)
    assert (led / 'brightness').read_text() == '40'
    assert (led / 'multi_intensity').read_text() == '10 20 30'
    assert (led / 'trigger').read_text() == 'none'
