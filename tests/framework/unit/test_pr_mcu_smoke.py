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

from fone_testing.agents.linux import mcu_interconnect as agent
from fone_testing.execution.qualification import Suite
from fone_testing.runtime.errors import Failure
from tests.framework.unit.test_mcu_contracts import conversion

SPEC = importlib.util.spec_from_file_location('pr_mcu_smoke', Path(__file__).parents[3] / 'tools/pr_mcu_smoke.py')
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


@pytest.fixture
def smoke_request():
    return {'schema': 1, 'request_id': 'mcu-123-2', 'run_id': 123, 'run_attempt': 2,
        'artifact_id': 456, 'pr_number': 99, 'firmware_commit': 'a'*40, 'source_sha': 'b'*40,
        'uf2_name': 'flipper-one-mcu-f2-firmware-pr99.uf2',
        'table_name': 'flipper-one-mcu-partition-table-pr99.uf2',
        'uf2_sha256': 'c'*64, 'table_sha256': 'd'*64,
        'linux_build_number': 137, 'linux_channel': 'release-candidate'}


@pytest.mark.parametrize('field,value', [('run_id', True), ('artifact_id', 0), ('request_id', 'mcu-123-1'),
    ('firmware_commit', 'a'*8), ('uf2_sha256', 'a'*63), ('uf2_name', '../evil.uf2'),
    ('uf2_name', 'flipper-one-mcu-f1-firmware-pr99.uf2'), ('linux_build_number', ''),
    ('linux_channel', 'latest')])
def test_request_rejects_ambiguous_identity(smoke_request, field, value):
    smoke_request[field] = value
    with pytest.raises(ValueError):
        smoke.validate_request(smoke_request)


@pytest.fixture
def source(smoke_request):
    return {
        '/actions/runs/123': {'event': 'pull_request', 'path': '.github/workflows/build.yml',
                             'head_sha': 'a'*40, 'run_attempt': 2},
        '/pulls/99': {'state': 'open', 'head': {'sha': 'a'*40, 'repo': {'full_name': smoke.SOURCE}}},
        '/actions/artifacts/456': {'name': 'firmware-f2', 'expired': False,
                                   'workflow_run': {'id': 123}, 'size_in_bytes': 512},
    }


def test_source_must_be_the_current_internal_pr_and_exact_artifact(smoke_request, source):
    assert smoke.verify_source(smoke_request, source.__getitem__)['name'] == 'firmware-f2'
    mutations = [('/actions/runs/123', 'event', 'push'), ('/actions/runs/123', 'run_attempt', 1),
                 ('/actions/runs/123', 'head_sha', 'e'*40), ('/actions/artifacts/456', 'expired', True)]
    for path, key, value in mutations:
        bad = copy.deepcopy(source)
        bad[path][key] = value
        with pytest.raises(ValueError):
            smoke.verify_source(smoke_request, bad.__getitem__)
    for field, value in [('sha', 'f'*40), ('repo', {'full_name': 'someone/fork'})]:
        bad = copy.deepcopy(source)
        bad['/pulls/99']['head'][field] = value
        with pytest.raises(ValueError, match='stale, closed or from a fork'):
            smoke.verify_source(smoke_request, bad.__getitem__)
    source['/actions/artifacts/456']['workflow_run']['id'] = 124
    with pytest.raises(ValueError, match='Artifact'):
        smoke.verify_source(smoke_request, source.__getitem__)


def zip_images(smoke_request, data):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        for name in (smoke_request['uf2_name'], smoke_request['table_name']):
            archive.writestr(name, data[name])
        archive.writestr('../../never-extract-me', b'not executable')
    return output.getvalue()


@pytest.mark.parametrize('build,channel', [(137, 'release-candidate'), (None, 'nightly')])
def test_pr_preparation_uses_exact_uf2_and_pinned_linux(smoke_request, tmp_path, monkeypatch, conversion, build, channel):
    smoke_request.update(linux_build_number=build, linux_channel=channel)
    selected, images, _, _ = conversion
    data = {smoke_request['uf2_name']: images['firmware'], smoke_request['table_name']: images['table']}
    for name, field in (('uf2_name', 'uf2_sha256'), ('table_name', 'table_sha256')):
        smoke_request[field] = hashlib.sha256(data[smoke_request[name]]).hexdigest()
    archive = zip_images(smoke_request, data)
    monkeypatch.setattr(smoke, 'verify_source', lambda value: {'digest': 'sha256:' + hashlib.sha256(archive).hexdigest()})
    monkeypatch.setattr(smoke, 'artifact_zip', lambda artifact_id: archive)
    expected = {'schema': 1, 'hardware': 'flipper-one',
                'linux': {'sha256': 'f'*64, 'expect': {'BUILD_ID': '1371', 'kernel': 'kernel', 'profile': 'Desktop'}}}
    def resolve(client, build, **kwargs):
        assert build == smoke_request['linux_build_number'] and kwargs == {'channel': channel}
        return copy.deepcopy(expected), {'archive': {'verified_local': False}}
    monkeypatch.setattr(smoke.candidates, 'resolve', resolve)
    monkeypatch.setattr(smoke.candidates, 'download_archive', lambda archive, output: (output / 'bundle.tar.zst').write_bytes(b'linux'))
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary'))
    smoke.prepare(smoke_request, tmp_path / 'candidate')
    candidate = json.loads((tmp_path / 'candidate/candidate.json').read_text())
    provenance = json.loads((tmp_path / 'candidate/provenance.json').read_text())
    assert candidate['linux'] == expected['linux']
    assert candidate['mcu']['expect']['rp2350_firmware_commit'] == 'aaaaaaa'
    assert provenance['mcu_pr']['artifact_id'] == 456
    assert provenance['mcu']['firmware']['sha256'] == smoke_request['uf2_sha256']
    assert not (tmp_path / 'never-extract-me').exists()
    smoke_request['uf2_sha256'] = 'f'*64
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        smoke.read_images(archive, smoke_request)


def test_mcu_profile_rejects_an_unpinned_linux_baseline(tmp_path):
    (tmp_path / 'candidate.json').write_text(json.dumps({'mcu': {}}))
    (tmp_path / 'provenance.json').write_text('{}')
    suite = Suite(SimpleNamespace(output=tmp_path / 'output', candidate_dir=tmp_path,
                                  started_at=None, timeout_seconds=60, profile='qualification-mcu'))
    with pytest.raises(Failure, match='pinned Linux'):
        suite.load_candidate()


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
    suite.dut.firmware.identity = Mock()
    suite.shell.run = Mock()
    with pytest.raises(Failure):
        suite.dut.firmware.interconnect('led')
    suite.shell.run.assert_not_called()
    suite.dut.firmware.identity.assert_not_called()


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
    monkeypatch.setenv('TEST_OUTCOME', 'failure')
    monkeypatch.setenv('SYSTEM_OUTCOME', 'success')
    monkeypatch.setenv('UNITS_OUTCOME', 'failure')
    smoke.receipt(smoke_request, tmp_path / 'result.json')
    value = json.loads((tmp_path / 'result.json').read_text())
    assert value['system_outcome'] == 'success'
    assert value['units_outcome'] == value['test_outcome'] == 'failure'
    assert value['request_id'] == smoke_request['request_id']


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
