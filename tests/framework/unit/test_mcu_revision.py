"""An explicit MCU publication must preserve the independently pinned Linux pair."""
import copy
import importlib.util
import io
import json
from pathlib import Path

from tests.framework.unit.test_mcu_contracts import conversion

SPEC = importlib.util.spec_from_file_location('prepare_mcu_revision', Path(__file__).parents[3] / 'tools/prepare_mcu_revision.py')
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


def test_explicit_revision_keeps_the_linux_pin_and_verifies_the_converted_mcu(tmp_path, monkeypatch, conversion):
    selected, data, _, _ = conversion
    base = tool.candidates.ARTIFACTS + 'mcu-firmware/mcu=' + selected['revision']
    selected.update(branch='dev', target='2', manifest_url=base + '/manifest.json',
                    build={'builderid': 12, 'complete': True, 'results': 0})
    selected['firmware']['url'] = base + '/f2/flipperone-mcu-firmware.uf2'
    selected['partition_table']['url'] = tool.mcu.INDEX + 'flipper-one-mcu-partition-table-dev-17112026-aaaaaaaa.uf2'
    # The converter requires the qualified table size; this fixture intentionally
    # uses a small synthetic table, so replace that metadata check only.
    original_validate = tool.mcu.validate_metadata
    def validate(value, revision):
        check = copy.deepcopy(value)
        check['partition_table']['size_bytes'] = 512
        original_validate(check, revision)
    monkeypatch.setattr(tool.mcu, 'validate_metadata', validate)
    linux = {'schema': 1, 'hardware': 'flipper-one',
             'linux': {'sha256': 'f'*64, 'expect': {'BUILD_ID': '1491', 'kernel': 'pinned', 'profile': 'Desktop'}}}
    def resolve(client, number, **kwargs):
        assert number == 149 and kwargs == {'channel': 'nightly'}
        return copy.deepcopy(linux), {'archive': {'verified_local': False}}
    monkeypatch.setattr(tool.candidates, 'resolve', resolve)
    monkeypatch.setattr(tool.mcu, 'resolve_revision', lambda client, revision: copy.deepcopy(selected))
    monkeypatch.setattr(tool.candidates, 'download_archive', lambda archive, output: (output / 'bundle.tar.zst').write_bytes(b'linux'))
    images = {selected['firmware']['url']: data['firmware'], selected['partition_table']['url']: data['table']}
    monkeypatch.setattr(tool.candidates, 'request', lambda url: io.BytesIO(images[url]))
    monkeypatch.setattr(tool.candidates, 'write_selection_summary', lambda *args, **kwargs: None)
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary'))
    tool.prepare(selected['revision'], tmp_path / 'candidate', build_number=149)
    candidate = json.loads((tmp_path / 'candidate/candidate.json').read_text())
    provenance = json.loads((tmp_path / 'candidate/provenance.json').read_text())
    assert candidate['linux'] == linux['linux']
    assert candidate['mcu']['expect']['rp2350_firmware_commit'] == 'aaaaaaa'
    assert provenance['mcu_selection'] == 'explicit-published-revision'
    assert provenance['mcu']['image']['verified_local'] is True
