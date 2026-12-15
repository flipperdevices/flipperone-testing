"""Run preflight name selection on a fake mounted top level without product writes."""

import pytest

from fone_testing.sdk import Profile
from tests.linux.profiles.live_agent import Scenario


@pytest.mark.parametrize('role,name', [(Profile.BASE, 'Basic'), (Profile.BASE, 'Minimal'),
                                       (Profile.DESKTOP, 'Desktop-Computer'), (Profile.DESKTOP, 'Desktop')])
def test_preflight_pins_the_installed_name_for_later_actions(tmp_path, role, name):
    (tmp_path / ('@' + name)).mkdir()
    request = {'token': 'a' * 32, 'kind': role.canonical}
    root = {'fsroot': '/@original'}
    first = Scenario(request, root, tmp_path)
    assert first.kind == name
    assert first.name == '@' + name + '_FoTest_' + request['token']
    other = next(alias for alias in role.value if alias != name)
    (tmp_path / ('@' + other)).mkdir()
    with pytest.raises(ValueError, match='exactly one'):
        Scenario(request, root, tmp_path)
    locked = {**first.request, 'original': {'name': '@original'}}
    assert Scenario(locked, root, tmp_path).name == first.name
