"""Use the published rootfs location for the exact build running on the DUT."""
from unittest.mock import Mock

import pytest

from fone_testing.infrastructure.builds.candidates import ARTIFACTS, ResolveError
from fone_testing.infrastructure.builds.profile_stock import profile_stock_pack
from fone_testing.sdk import Profile


def published(index, number=123):
    client = Mock()
    client.json.side_effect = [
        {'builds': [{'builderid': 11, 'buildid': 456, 'number': 123, 'complete': True, 'results': 0}]},
        {'steps': [{'name': 'artifact-index-url', 'urls': [{'url': index}]}]},
        {'build': {'builder': 'rootfs', 'number': number},
         'files': [{'path': profile.pack_name(123), 'size': 100, 'sha256': 'a' * 64}
                   for profile in (Profile.ROUTER, Profile.MEDIA_BOX)]},
    ]
    return client


@pytest.mark.parametrize('key', ['tests=abc__scripts=def', 'scripts=def', 'new=abc'])
@pytest.mark.parametrize('profile', [Profile.ROUTER, Profile.MEDIA_BOX])
def test_stock_uses_buildbot_index(profile, key):
    directory = ARTIFACTS + 'rootfs/' + key + '/'
    client = published(directory + 'index.html')
    pack = profile_stock_pack(profile, '123', client)
    client.json.assert_called_with(directory + 'manifest.json')
    assert pack['url'] == directory + profile.pack_name(123)


@pytest.mark.parametrize('index', ['https://example.org/rootfs/key/index.html',
                                   ARTIFACTS + 'rootfs/../other/index.html'])
def test_untrusted_index_is_not_fetched(index):
    client = published(index)
    with pytest.raises(ResolveError, match='rootfs'):
        profile_stock_pack(Profile.ROUTER, '123', client)
    assert client.json.call_count == 2


def test_stock_must_match_booted_build():
    with pytest.raises(ResolveError, match='booted build'):
        profile_stock_pack(Profile.ROUTER, '123', published(ARTIFACTS + 'rootfs/key/index.html', 124))
