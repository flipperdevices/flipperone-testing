"""The bundle pin selects the MCU publication, including its debugging symbols."""
from unittest.mock import Mock

import pytest

from fone_testing.infrastructure.builds import candidates, mcu

REV = 'a' * 40
TAG = '0.2.0-rc3'
KEY = 'mcu-firmware/mcu=' + REV
UF2 = {'path': 'f2/flipperone-mcu-firmware.uf2', 'size': 512, 'sha256': 'b' * 64}


def release_pin(ref, revision=REV):
    pins = {name: {'ref': branch, 'revision': REV} for name, branch in candidates.PIN_POLICY.items()}
    sources = {name: {'branch': pin['ref'], 'revision': REV} for name, pin in pins.items()}
    sources['update-bundles'] = {'branch': candidates.RELEASE_CANDIDATE}
    pins['mcu-firmware'] = {'ref': ref, 'revision': revision}
    return candidates.validate_pins(pins, sources, candidates.RELEASE_CANDIDATE)


@pytest.mark.parametrize('pin', [TAG, 'refs/tags/' + TAG])
def test_rc_pin_preserves_revision_with_a_dev_bundle_stamp(pin):
    assert release_pin(pin) == TAG
    with pytest.raises(ValueError, match='Invalid release pin: mcu-firmware'):
        release_pin(pin, 'f' * 40)


@pytest.mark.parametrize('pin', ['refs/tags/dev', 'refs/heads/' + TAG, 'refs/tags/refs/tags/' + TAG])
def test_invalid_tag_cannot_select_a_publication(pin):
    with pytest.raises(ValueError, match='Unsupported MCU publication ref'):
        release_pin(pin)


def publication(client, ref, suffix):
    item = {'name': 'mcu-firmware', 'builder': 'mcu-firmware', 'artifact_key': KEY + suffix}
    bundle = {'items': [item], 'files': [{**UF2, 'path': 'mcu/' + UF2['path']}]}
    return mcu.resolve_metadata(client, bundle, {'mcu-firmware': {'revision': REV}}, ref)


@pytest.mark.parametrize('ref,suffix', [
    ('dev', ''), ('dev', '__ref=dev'), (TAG, '__ref=' + TAG),
])
def test_firmware_and_symbols_use_the_same_pinned_publication(monkeypatch, ref, suffix):
    stamp = {'codebase': 'mcu-firmware', 'branch': ref, 'revision': REV}
    component = {'sourcestamps': [stamp], 'build': {'builder': 'mcu-firmware', 'number': 7},
                 'files': [UF2, {**UF2, 'path': 'f2/flipperone-mcu-firmware.elf'}]}
    client = Mock()
    client.json.side_effect = [component, {'builds': [
        {'builderid': 12, 'number': 7, 'complete': True, 'results': 0}]}]
    client.text.return_value = '<a href="flipper-one-mcu-partition-table-dev-18092026-aaaaaaaa.uf2">table</a>'
    monkeypatch.setattr(mcu, 'converter', lambda: {'policy': {'partition_table_sha256': 'f' * 64}})
    selected = publication(client, ref, suffix)
    assert selected['manifest_url'] == candidates.ARTIFACTS + KEY + suffix + '/manifest.json'
    assert selected['firmware']['sha256'] == UF2['sha256']
    mcu.validate_metadata(selected, REV, ref)
    selected['symbols']['url'] = selected['symbols']['url'].replace(REV, 'c' * 40)
    with pytest.raises(ValueError, match='symbols'):
        mcu.validate_metadata(selected, REV, ref)


@pytest.mark.parametrize('ref,suffix', [
    ('dev', '__ref=../tag'), ('dev', '__ref=tag?other=1'), ('dev', '/other'), ('dev', '__ref=' + TAG),
    (TAG, ''), (TAG, '__ref=dev'), (TAG, '__ref=0.2.0-rc2'),
])
def test_mismatched_component_key_fails_before_download(ref, suffix):
    client = Mock()
    with pytest.raises(ValueError, match='MCU artifact identity'):
        publication(client, ref, suffix)
    client.json.assert_not_called()


@pytest.mark.parametrize('branch,revision', [('dev', REV), ('refs/tags/0.2.0-rc2', REV), (TAG, 'f' * 40)])
def test_wrong_component_stamp_is_rejected(branch, revision):
    client = Mock()
    client.json.return_value = {'sourcestamps': [{'codebase': 'mcu-firmware', 'branch': branch, 'revision': revision}]}
    with pytest.raises(ValueError, match='MCU (publication ref|source revision) mismatch'):
        publication(client, TAG, '__ref=' + TAG)
