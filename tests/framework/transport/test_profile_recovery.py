"""Verified cleanup preserves the original verdict. Unsafe cleanup blocks the DUT."""
import json
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from fone_testing.runtime.errors import Failure
from fone_testing.runtime.resources import DeviceResources
from fone_testing.sdk import Profile
from tests.e2e.user_update.session import UserUpdateScenario, user_update_scenario
from tests.linux.profiles.session import ProfileScenario, profile_scenario


@pytest.fixture(params=['profile', 'user-update'])
def recovery(request, tmp_path, monkeypatch):
    resources = DeviceResources(output=tmp_path, timeout_seconds=3600)
    resources.network = {'username': 'test', 'address': '192.0.2.1'}
    resources.shell = Mock()
    lab = Mock()
    original = dict(filesystem_uuid='fs', name_new='@clone', name='@Desktop-Computer',
                    subvolume={'UUID': 'original'}, runtime={}, guard={}, entries={}, catalog={},
                    host_keys=['test-key'], network_link={})
    receipt = {key: original[key] for key in ('guard', 'entries', 'catalog')}

    def probe(self, action):
        if action == 'preflight':
            return original
        if action == 'runtime':
            if request.param == 'profile' and not lab.switch_runtime.called:
                raise Failure('no prepared SSH lease')
            return dict(uuid='fs', profile=original, fsroot='/' + original['name'],
                        origin_sentinel='original-' + self.request['token'] + '\n')
        if action == 'cleanup':
            return receipt
        assert action == 'restore_home'

    if request.param == 'profile':
        report = {'report': {'versions': {'linux': {'profile': 'Desktop-Computer'}}}}
        (tmp_path / 'runtime-linux.json').write_text(json.dumps(report))
        scenario = profile_scenario(resources, Profile.MEDIA_BOX, lab=lab)
        monkeypatch.setattr(ProfileScenario, '_probe', probe)
    else:
        monkeypatch.setattr(UserUpdateScenario, '_probe', probe)
        lab.discover_network.side_effect = Failure('console unavailable')
        lab.refresh_network.return_value = resources.network
        scenario = user_update_scenario(resources, '1589', '1634', lab=lab)
    return scenario, resources, receipt


@pytest.mark.parametrize('failed', [False, True])
def test_verified_recovery_preserves_verdict(recovery, failed):
    scenario, resources, receipt = recovery
    verdict = pytest.raises(Failure, match='FO_START timeout') if failed else nullcontext()
    with verdict, scenario as case:
        case.mutated = True
        if failed:
            raise Failure('FO_START timeout')
    assert case.restored == receipt
    assert resources.quarantined is None


def test_changed_boot_catalog_still_blocks_next_case(recovery):
    scenario, resources, receipt = recovery
    receipt['entries'] = {'unexpected': 'entry'}
    with pytest.raises(Failure, match='boot catalog changed'):
        with scenario as case:
            case.mutated = True
    assert 'boot catalog changed' in resources.quarantined
