"""Inspect real collection: mixin reuse must preserve each product domain."""
import json
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[3]
COLLECT = r'''
import inspect, json, sys
from pathlib import Path
import pytest
from fo_testing.pytest_plugin.taxonomy import case_metadata
class Inventory:
    def pytest_collection_finish(self, session):
        rows = [{'nodeid': item.nodeid, 'metadata': case_metadata(item),
                 'support': bool(item.get_closest_marker('fo_support')),
                 'baseline': bool(item.get_closest_marker('device_baseline')),
                 'linux_smoke': bool(item.get_closest_marker('linux_smoke')),
                 'title': getattr(item.obj, '__allure_display_name__', None),
                 'source': Path(inspect.getsourcefile(item.obj)).relative_to(Path.cwd()).as_posix()}
                for item in session.items]
        Path(sys.argv[1]).write_text(json.dumps(rows), encoding='utf-8')
raise SystemExit(pytest.main(['-q', '-p', 'no:cacheprovider', '--collect-only', 'tests/product'], plugins=[Inventory()]))
'''


def test_all_product_variants_have_titles_and_keep_domain_metadata_in_qualification(tmp_path):
    destination = tmp_path / 'collection.json'
    proc = subprocess.run([sys.executable, '-c', COLLECT, str(destination)], cwd=ROOT,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rows = json.loads(destination.read_text())
    assert len(rows) == 143
    assert sum(row['support'] for row in rows) == 3
    assert sum(row['baseline'] for row in rows) == 28
    assert sum(row['linux_smoke'] for row in rows) == 22
    assert sum('system/qualification/' in row['nodeid'].replace('\\', '/') for row in rows) == 101
    baseline_paths = {row['nodeid'].replace('\\', '/').split('/')[2] for row in rows if row['baseline']}
    assert baseline_paths == {'audio', 'boot', 'compute', 'controls', 'display', 'firmware',
                              'networking', 'power', 'storage', 'system'}
    assert all(row['title'] for row in rows)
    assert all(row['source'].startswith('tests/product/') for row in rows)
    expected = {
        'test_analog_audio_initialized': ('Audio', 'Hardware'),
        'test_ufs_initialized': ('Storage', 'Hardware'),
        'test_gpu_initialized': ('GPU', 'Hardware'),
        'test_wifi_initialized': ('Wi-Fi', 'Hardware'),
        'test_wifi_connection': ('Wi-Fi', 'Connectivity'),
        'test_input_device_initialized': ('Device Controls', 'Hardware'),
    }
    for row in rows:
        if row['support']:
            assert row['metadata'] is None
            continue
        metadata = row['metadata']
        assert all(metadata[field] for field in ('component', 'suite', 'level'))
        for method, values in expected.items():
            if row['nodeid'].split('::')[-1].split('[')[0] == method:
                assert (metadata['component'], metadata['suite']) == values, row


@pytest.mark.parametrize('selection,expected', [('device_baseline', 0), ('not device_baseline', 4)])
def test_direct_connection_policy_runs_after_marker_selection(selection, expected):
    proc = subprocess.run([sys.executable, '-m', 'pytest', '-p', 'no:cacheprovider', '--collect-only',
                           'tests/product', '-m', selection, '--dut-host', '192.0.2.1', '-q'],
                          cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert proc.returncode == expected, proc.stdout + proc.stderr
