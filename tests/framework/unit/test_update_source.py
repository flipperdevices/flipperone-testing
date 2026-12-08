"""An update source is an older successful release, pinned once per lease."""
from unittest.mock import MagicMock, Mock
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from fone_testing.infrastructure.builds import update_source


def bundle(number, channel='release-candidate', result=0):
    return {'number': number, 'complete': True, 'results': result,
            'properties': {'bundle_channel': [channel]}}


def test_release_source_skips_target_newer_builds_and_non_releases(monkeypatch):
    client = Mock()
    client.json.return_value = {'builds': [bundle(9, 'nightly'), bundle(8, result=1), bundle(7), bundle(6)]}
    resolve = Mock(side_effect=[(None, {'rootfs': {'build_id': '101'}}),
                               (None, {'rootfs': {'build_id': '100', 'manifest_url': 'https://example.invalid/rootfs'},
                                       'metadata_sha256': {'manifest': 'verified'}})])
    monkeypatch.setattr(update_source, 'resolve', resolve)
    value = update_source.release_source('101', client)
    assert value == {'source': '100', 'target': '101', 'release_bundle': 6,
                     'rootfs_manifest_url': 'https://example.invalid/rootfs',
                     'metadata_sha256': {'manifest': 'verified'}}
    assert [call.args[1] for call in resolve.call_args_list] == [7, 6]


def test_missing_older_release_is_an_error_instead_of_skipping_the_case(monkeypatch):
    client = Mock()
    client.json.return_value = {'builds': [bundle(7)]}
    monkeypatch.setattr(update_source, 'resolve', Mock(return_value=(None, {'rootfs': {'build_id': '101'}})))
    with pytest.raises(ValueError, match='No published release rootfs older'):
        update_source.release_source('101', client)


def test_retired_release_does_not_hide_an_older_available_release(monkeypatch):
    client = Mock()
    client.json.return_value = {'builds': [bundle(8), bundle(7)]}
    monkeypatch.setattr(update_source, 'resolve', Mock(side_effect=[
        HTTPError('https://example.invalid/retired', 404, 'retired', {}, None),
        (None, {'rootfs': {'build_id': '100', 'manifest_url': 'https://example.invalid/rootfs'},
                'metadata_sha256': {}}),
    ]))
    assert update_source.release_source('101', client)['source'] == '100'


def test_auth_failure_cannot_change_the_update_source(monkeypatch):
    client = Mock()
    client.json.return_value = {'builds': [bundle(8), bundle(7)]}
    resolve = Mock(side_effect=HTTPError('https://example.invalid/private', 403, 'forbidden', {}, None))
    monkeypatch.setattr(update_source, 'resolve', resolve)
    with pytest.raises(HTTPError):
        update_source.release_source('101', client)
    assert resolve.call_count == 1


@pytest.mark.parametrize('target', [None, 101, '0', 'candidate', '101; command'])
def test_source_resolution_rejects_non_numeric_targets_without_network(target):
    client = Mock()
    with pytest.raises(ValueError, match='numeric rootfs'):
        update_source.release_source(target, client)
    client.json.assert_not_called()


def test_user_update_pins_candidate_and_reuses_the_release_source(monkeypatch):
    from tests.product.profiles.conftest import update_builds, update_selection
    monkeypatch.delenv('FO_TEST_LINUX_UPDATE_BUILD', raising=False)
    monkeypatch.delenv('FO_TEST_LINUX_UPDATE_SOURCE_BUILD', raising=False)
    choose = Mock(return_value={'source': '100', 'target': '101'})
    monkeypatch.setattr(update_source, 'release_source', choose)
    config = SimpleNamespace(getoption=lambda name: None)
    suite = SimpleNamespace(profile='qualification-linux', expected={'BUILD_ID': '101'})
    report = MagicMock()
    selection = update_selection.__wrapped__(suite, config)
    sources = {}
    assert update_builds.__wrapped__(selection, suite, report, sources) == ('100', '101')
    assert update_builds.__wrapped__(selection, suite, report, sources) == ('100', '101')
    choose.assert_called_once_with('101')


def test_user_update_cannot_qualify_a_different_target(monkeypatch):
    from tests.product.profiles.conftest import update_selection
    monkeypatch.setenv('FO_TEST_LINUX_UPDATE_BUILD', '102')
    config = SimpleNamespace(getoption=lambda name: None)
    suite = SimpleNamespace(profile='qualification-linux', expected={'BUILD_ID': '101'})
    with pytest.raises(pytest.fail.Exception, match='exact selected'):
        update_selection.__wrapped__(suite, config)
