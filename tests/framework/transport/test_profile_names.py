"""Run preflight name selection on a fake mounted top level without product writes."""
from types import SimpleNamespace

import pytest

from fone_testing.sdk import Profile
from tests.e2e.user_update import agent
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


def test_update_rejection_and_cleanup_use_only_the_selected_build(tmp_path, monkeypatch):
    s = SimpleNamespace(top=tmp_path, kind=Profile.DESKTOP.canonical, original={'catalog': {}},
                        request={'source_build': '100', 'target_build': '101'})
    files = ['Basic_101_stock_pack.zst', 'Desktop-Computer_101_stock_inc_pack.zst']
    manifest = {'build': {'number': 101}, 'files': [{'path': path} for path in files],
                'sourcestamps': [{'codebase': 'buildscripts', 'branch': 'dev'}]}
    monkeypatch.setattr(agent, 'published_builds', lambda: [('url', manifest)])
    assert agent.invalid_candidate(s)[2]['path'] == files[0]
    base = '@stock-snapshots/@Basic_101_stock'
    (tmp_path / base).mkdir(parents=True)
    assert agent.invalid_candidate(s)[2]['path'] == files[1]
    monkeypatch.setattr(agent, 'read_state', lambda _: {})
    assert agent.added_stocks(s, [base, '@stock-snapshots/@Basic_99_stock']) == [base]
    with pytest.raises(ValueError, match='exactly one BASE'):
        agent.added_stocks(s, [base, '@stock-snapshots/@Minimal_101_stock'])
