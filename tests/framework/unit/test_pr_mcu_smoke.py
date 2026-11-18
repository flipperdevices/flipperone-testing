"""Native MCU artifacts retain exact build provenance and firmware checks."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fone_testing.agents.linux import mcu_interconnect as agent
from fone_testing.execution.qualification import Suite
from fone_testing.runtime.errors import Failure
from tests.framework.unit.test_mcu_contracts import conversion

SPEC = importlib.util.spec_from_file_location('pr_mcu_smoke', Path(__file__).parents[3] / 'tools/pr_mcu_smoke.py')
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


@pytest.fixture
def source(tmp_path):
    event = {'pull_request': {'number': 99, 'head': {'sha': 'a'*40,
        'repo': {'full_name': smoke.SOURCE, 'fork': False}}}}
    path = tmp_path / 'event.json'
    path.write_text(json.dumps(event))
    return {'GITHUB_REPOSITORY': smoke.SOURCE, 'GITHUB_EVENT_NAME': 'pull_request',
            'GITHUB_EVENT_PATH': str(path), 'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '2',
            'GITHUB_SHA': 'b'*40}


@pytest.mark.parametrize('field,value', [('GITHUB_REPOSITORY', 'someone/fork'),
    ('GITHUB_EVENT_NAME', 'push'), ('GITHUB_RUN_ID', '0'), ('GITHUB_RUN_ATTEMPT', 'invalid')])
def test_source_rejects_an_unrelated_workflow(source, field, value):
    source[field] = value
    with pytest.raises(ValueError):
        smoke.source_identity('a'*40, 'pr99', source)


def test_source_rejects_fork_and_mismatched_commit(source):
    with pytest.raises(ValueError, match='head commit'):
        smoke.source_identity('c'*40, 'pr99', source)
    path = Path(source['GITHUB_EVENT_PATH'])
    event = json.loads(path.read_text())
    event['pull_request']['head']['repo']['fork'] = True
    path.write_text(json.dumps(event))
    with pytest.raises(ValueError, match='head commit'):
        smoke.source_identity('a'*40, 'pr99', source)


@pytest.mark.parametrize('suffix', ['', '../other', 'a/b', 'a\\b', 'a\n', 'a'*201])
def test_source_rejects_unsafe_artifact_suffix(source, suffix):
    with pytest.raises(ValueError, match='suffix'):
        smoke.source_identity('a'*40, suffix, source)


@pytest.mark.parametrize('build,channel', [(137, 'release-candidate'), (None, 'nightly')])
def test_pr_preparation_uses_exact_uf2_and_pinned_linux(source, tmp_path, monkeypatch, conversion, build, channel):
    value = smoke.source_identity('a'*40, 'pr99', source)
    selected, images, _, _ = conversion
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    for field, data in (('uf2_name', images['firmware']), ('table_name', images['table'])):
        (artifacts / value[field]).write_bytes(data)
    expected = {'schema': 1, 'hardware': 'flipper-one',
                'linux': {'sha256': 'f'*64, 'expect': {'BUILD_ID': '1371', 'kernel': 'kernel', 'profile': 'Desktop'}}}
    def resolve(client, number, **kwargs):
        assert number == build and kwargs == {'channel': channel}
        return copy.deepcopy(expected), {'archive': {'verified_local': False}}
    monkeypatch.setattr(smoke.candidates, 'resolve', resolve)
    monkeypatch.setattr(smoke.candidates, 'download_archive', lambda archive, output: (output / 'bundle.tar.zst').write_bytes(b'linux'))
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary'))
    smoke.prepare(value, artifacts, tmp_path / 'candidate', build_number=build, channel=channel)
    candidate = json.loads((tmp_path / 'candidate/candidate.json').read_text())
    provenance = json.loads((tmp_path / 'candidate/provenance.json').read_text())
    assert candidate['linux'] == expected['linux']
    assert candidate['mcu']['expect']['rp2350_firmware_commit'] == 'aaaaaaa'
    assert provenance['mcu_pr']['run_id'] == 123
    assert provenance['mcu_pr']['artifact_name'] == 'firmware-f2'
    assert provenance['mcu']['firmware']['sha256'] == hashlib.sha256(images['firmware']).hexdigest()
    (artifacts / value['table_name']).write_bytes(b'unqualified table')
    with pytest.raises(ValueError, match='partition table'):
        smoke.prepare(value, artifacts, tmp_path / 'bad', build_number=build, channel=channel)


def test_missing_and_symlink_artifacts_fail_before_conversion(source, tmp_path):
    value = smoke.source_identity('a'*40, 'pr99', source)
    with pytest.raises(ValueError, match='Missing'):
        smoke.read_images(tmp_path, value)
    other = tmp_path / 'other'
    other.write_bytes(b'firmware')
    (tmp_path / value['uf2_name']).symlink_to(other)
    with pytest.raises(ValueError, match='Missing'):
        smoke.read_images(tmp_path, value)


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
