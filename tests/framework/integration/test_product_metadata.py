"""Domain metadata and explicit profiles survive native pytest collection."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from fone_testing.execution.qualification_state import EXPECTED_COUNTS

ROOT = Path(__file__).resolve().parents[3]
COLLECT = r'''
import inspect, json, sys
from pathlib import Path
import pytest
from allure_pytest.utils import allure_full_name
from fone_testing.pytest_plugin.taxonomy import case_metadata
class Inventory:
    def pytest_collection_finish(self, session):
        rows = [{'nodeid': item.nodeid, 'fullName': allure_full_name(item), 'metadata': case_metadata(item),
                 'parameters': {k: repr(v) for k, v in getattr(getattr(item, 'callspec', None), 'params', {}).items()
                                if k != '_fone_profile_case'},
                 'support': bool(item.get_closest_marker('fone_support')),
                 'baseline': bool(item.get_closest_marker('device_baseline')),
                 'linux_smoke': bool(item.get_closest_marker('linux_smoke')),
                 'phase': item.get_closest_marker('nightly_phase').args[0] if item.get_closest_marker('nightly_phase') else None,
                 'title': getattr(item.obj, '__allure_display_name__', None),
                 'source': Path(inspect.getsourcefile(item.obj)).relative_to(Path.cwd()).as_posix()}
                for item in session.items]
        Path(sys.argv[1]).write_text(json.dumps(rows), encoding='utf-8')
options = ['-c', 'pyproject.toml', '-q', '-p', 'no:cacheprovider', '--collect-only']
if sys.argv[2]=='qualification':
    options+=['.','--fone-profile','qualification']
elif sys.argv[2]=='recovery':
    from tests.profiles.mcu_recovery import MCU_RECOVERY
    options += [selector for selection in MCU_RECOVERY for selector in selection.tests]
else:
    options+=['tests/product']
options += sys.argv[3:]
raise SystemExit(pytest.main(options, plugins=[Inventory()]))
'''


@pytest.mark.parametrize('profile,count', [('product', 126), ('qualification', 262)])
@pytest.mark.parametrize('removable_mount', [None, '/mnt/test-sd'])
def test_product_metadata_and_profile_ownership(tmp_path, monkeypatch, profile, count, removable_mount):
    if removable_mount is None:
        monkeypatch.delenv('FONE_NIGHTLY_REMOVABLE_MOUNT', raising=False)
    else:
        monkeypatch.setenv('FONE_NIGHTLY_REMOVABLE_MOUNT', removable_mount)
    destination = tmp_path / 'collection.json'
    proc = subprocess.run([sys.executable, '-c', COLLECT, str(destination), profile], cwd=ROOT,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rows = json.loads(destination.read_text())
    assert len(rows) == count
    assert all(row['title'] for row in rows)
    if profile == 'product':
        assert not any(row['support'] for row in rows)
        assert sum(row['baseline'] for row in rows) == 64
        assert sum(row['linux_smoke'] for row in rows) == 60
        paths = {row['nodeid'].split('/')[2] for row in rows if row['baseline']}
        assert paths == {'audio', 'boot', 'compute', 'controls', 'display', 'firmware',
                         'networking', 'power', 'storage', 'system'}
    else:
        assert sum(row['support'] for row in rows) == 5
        phase_counts = dict(EXPECTED_COUNTS)
        assert {phase: sum(row['phase'] == phase for row in rows) for phase in phase_counts} == phase_counts
        removable = [row for row in rows if 'TestRemovableStorageIntegrity::' in row['nodeid']]
        assert len(removable) == 1
        assert all(row['phase'] == 'removable-file-integrity' for row in removable)
        assert all('qualification' not in row['fullName'] for row in rows)
        functional = [row for row in rows if row['phase'] == 'functional-features']
        assert len(functional) == 18
        assert all('Nightly' in row['metadata']['release_lanes'] for row in functional)
    expected = {
        'test_analog_audio_initialized': ('Audio', 'Hardware'),
        'test_ufs_initialized': ('Storage', 'Hardware'),
        'test_gpu_initialized': ('GPU', 'Hardware'),
        'test_wifi_initialized': ('Wi-Fi', 'Hardware'),
        'test_wifi_connection': ('Wi-Fi', 'Connectivity'),
        'test_input_device_initialized': ('Device Controls', 'Hardware'),
    }
    for row in rows:
        assert row['source'].startswith('tests/support/' if row['support'] else 'tests/product/')
        if row['support']:
            assert row['metadata'] is None
            continue
        metadata = row['metadata']
        assert all(metadata[field] for field in ('component', 'suite', 'level'))
        assert metadata['test_type'] in ('Functional', 'Non-functional')
        assert {'Nightly', 'RC'} <= set(metadata['release_lanes'])
        for method, values in expected.items():
            if row['nodeid'].split('::')[-1].split('[')[0] == method:
                assert (metadata['component'], metadata['suite']) == values, row


@pytest.mark.parametrize('selection,expected', [('device_baseline', 0), ('user_update', 0), ('not device_baseline', 4)])
def test_direct_connection_policy_runs_after_marker_selection(selection, expected):
    proc = subprocess.run([sys.executable, '-m', 'pytest', '-p', 'no:cacheprovider', '--collect-only',
                           'tests/product', '-m', selection, '--dut-host', '192.0.2.1', '-q'],
                          cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert proc.returncode == expected, proc.stdout + proc.stderr


@pytest.mark.parametrize('arguments', [
    ['.', '--dut-host', '192.0.2.1'],
    ['tests/product/audio/test_initialization.py'],
])
def test_profile_rejects_direct_access_and_partial_path_selection(arguments):
    proc = subprocess.run([sys.executable, '-m', 'pytest', '-c', 'pyproject.toml',
                           '--fone-profile', 'qualification', '--collect-only', *arguments],
                          cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 4, proc.stdout + proc.stderr


def test_missing_profile_selector_fails_during_collection():
    source = r'''
import pytest
import tests.profiles.qualification as profile
from fone_testing.execution.profiles import Selection
profile.QUALIFICATION += (Selection('user-update',
    ('tests/product/audio/test_initialization.py::TestAudioInitialization::test_missing',)),)
raise SystemExit(pytest.main(['-c', 'pyproject.toml', '.', '--fone-profile', 'qualification', '--collect-only', '-q']))
'''
    proc = subprocess.run([sys.executable, '-c', source], cwd=ROOT,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert 'Profile selectors matched no tests' in proc.stdout + proc.stderr


@pytest.mark.parametrize('profile', ['product', 'qualification'])
def test_type_filters_are_disjoint_and_complete(tmp_path, profile):
    inventories = {}
    for selection in (None, 'functional', 'nonfunctional'):
        destination = tmp_path / f'{selection}.json'
        args = ['-m', selection] if selection else []
        proc = subprocess.run([sys.executable, '-c', COLLECT, str(destination), profile, *args],
                              cwd=ROOT, capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        inventories[selection] = json.loads(destination.read_text())
    complete = {row['nodeid'] for row in inventories[None] if not row['support']}
    selected = {}
    for marker, test_type in [('functional', 'Functional'), ('nonfunctional', 'Non-functional')]:
        rows = inventories[marker]
        assert rows and all(not row['support'] and row['metadata']['test_type'] == test_type for row in rows)
        selected[marker] = {row['nodeid'] for row in rows}
    assert not selected['functional'] & selected['nonfunctional']
    assert selected['functional'] | selected['nonfunctional'] == complete
    if profile == 'product':
        assert len(selected['functional']) == 113
        assert len(selected['nonfunctional']) == 13


def test_product_check_requires_type_before_preparation(tmp_path):
    product = tmp_path / 'tests/product'
    product.mkdir(parents=True)
    (tmp_path / 'conftest.py').write_text(
        'from pathlib import Path\n'
        'import fone_testing.pytest_plugin.reporting as reporting\n'
        'reporting.PROJECT_ROOT = Path(__file__).parent\n'
        'pytest_plugins = ["fone_testing.pytest_plugin.reporting"]\n')
    (product / 'test_missing.py').write_text('''
import allure, pytest
@pytest.fixture(autouse=True)
def preparation():
    raise AssertionError('Preparation must not run')
@allure.title('Missing classification')
@pytest.mark.fone_metadata(component='CPU', suite='Hardware', level='Component')
def test_missing():
    pass
''')
    proc = subprocess.run([sys.executable, '-m', 'pytest', '-c', str(ROOT / 'pyproject.toml'),
                           str(product), '-q'], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert 'Product checks require test_type' in proc.stderr
    assert 'Preparation must not run' not in proc.stdout + proc.stderr


def test_nightly_and_recovery_cover_every_product_parameter_variant(tmp_path):
    inventories = {}
    for profile in ('product', 'qualification', 'recovery'):
        path = tmp_path / f'{profile}.json'
        proc = subprocess.run([sys.executable, '-c', COLLECT, str(path), profile], cwd=ROOT,
                              capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        inventories[profile] = json.loads(path.read_text())
    def identities(rows):
        return {(row['fullName'], json.dumps(row['parameters'], sort_keys=True))
                for row in rows if not row['support']}
    nightly=identities(inventories['qualification'])
    explicit=identities(inventories['recovery'])
    assert not nightly & explicit
    assert identities(inventories['product']) == nightly | explicit
    assert len(identities(inventories['product'])) == 126
    assert len(nightly)==122 and len(explicit)==4
    assert all(row['source']=='tests/product/firmware/test_mcu_recovery.py' for row in inventories['recovery'])


@pytest.mark.parametrize('extra, message', [
    ([], '--mcu-state mcu-standalone'),
    (['--mcu-state', 'mcu-standalone'], '--mcu-recovery-manifest'),
    (['tests/product/system/test_mcu_runtime.py'], 'separately from runtime continuity'),
])
def test_recovery_requires_explicit_isolated_execution(tmp_path, extra, message):
    proc = subprocess.run(
        [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
         'tests/product/firmware/test_mcu_recovery.py', *extra],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
        env={**os.environ, 'FO_LEASE': str(tmp_path / 'no-hardware-lease.json')},
    )
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert message in proc.stdout + proc.stderr


def test_new_unowned_product_case_cannot_silently_escape_nightly():
    source = '''
import allure, pytest
import tests.product.audio.test_initialization as audio
@allure.title('Unowned new product behavior')
@pytest.mark.fone_metadata(component='Audio', suite='Hardware', level='Component', test_type='Functional')
def test_new_product_behavior():
    pass
test_new_product_behavior.__module__ = audio.__name__
audio.test_new_product_behavior = test_new_product_behavior
raise SystemExit(pytest.main(['-c', 'pyproject.toml', '.', '--fone-profile', 'qualification', '--collect-only', '-q']))
'''
    proc = subprocess.run([sys.executable, '-c', source], cwd=ROOT,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert 'Product test is missing from the full nightly plan' in proc.stdout + proc.stderr
