"""Preparation error handling with a fake command transport."""
import pytest
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.prepared import PreparedDut
from fone_testing.reporting.evidence.sanitize import Sanitizer


def test_preparation_failure_discards_partial_ready_evidence(tmp_path, monkeypatch):
    from types import SimpleNamespace
    lease = tmp_path / 'lease.json'; lease.write_text('{"duts":[]}')
    monkeypatch.setenv('FO_LEASE', str(lease))
    dut = PreparedDut(SimpleNamespace(output=tmp_path/'results', started_at=None, timeout_seconds=30))
    from fone_testing.pytest_plugin.reporting import Reporting
    dut.resources.reporting = Reporting(Sanitizer(), enabled=False)
    def fail(*a, **k):
        (dut.resources.output / 'ready.json').write_text('{"password":"partial')
        raise Failure('preparation failed')
    monkeypatch.setattr(dut.resources.commands, 'run', fail)
    with pytest.raises(Failure, match='preparation failed'):
        dut.prepare('linux', 'linux')
    assert not (dut.resources.output / 'ready.json').exists()


@pytest.mark.parametrize('network,message', [
    ({'address': 'dut.example', 'username': 'user'}, 'not a literal IP address'),
    ({'address': '192.0.2.10', 'username': '-oProxyCommand=id'}, 'Invalid SSH username'),
    ({'address': '192.0.2.10'}, 'no SSH connection'),
])
def test_unusable_lease_ssh_connection_is_a_failure_and_is_not_kept(tmp_path, monkeypatch, network, message):
    import json
    from types import SimpleNamespace
    from fone_testing.pytest_plugin.reporting import Reporting
    lease = tmp_path / 'lease.json'
    lease.write_text(json.dumps({'duts': [{'name': 'dut0', 'network': {**network, 'password': 'private-login'}}]}))
    monkeypatch.setenv('FO_LEASE', str(lease))
    dut = PreparedDut(SimpleNamespace(output=tmp_path/'results', started_at=None, timeout_seconds=30))
    dut.resources.reporting = Reporting(Sanitizer(), enabled=False)
    def ready(argv, label, **kwargs):
        (dut.resources.output / 'ready.json').write_text(json.dumps({'ok': True, 'report': {'ok': True, 'state': 'linux'}}))
    monkeypatch.setattr(dut.resources.commands, 'run', ready)
    with pytest.raises(Failure, match=message):
        dut.prepare('linux', 'linux')
    assert dut.resources.network is None
    assert 'private-login' in dut.resources.secrets
