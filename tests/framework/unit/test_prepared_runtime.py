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
    dut.reporting = Reporting(Sanitizer(), enabled=False)
    def fail(*a, **k):
        (dut.output / 'ready.json').write_text('{"password":"partial')
        raise Failure('preparation failed')
    monkeypatch.setattr(dut.commands, 'run', fail)
    with pytest.raises(Failure, match='preparation failed'):
        dut.prepare('linux', 'linux')
    assert not (dut.output / 'ready.json').exists()
