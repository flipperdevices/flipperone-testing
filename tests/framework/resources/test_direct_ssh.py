"""Direct-device transport boundaries and fixture cleanup with fake SSH."""
import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fone_testing.infrastructure.transports import local_ssh
from fone_testing.platforms.linux.client import LinuxIdentity
from fone_testing.pytest_plugin.fixtures import runtime as fixtures
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.local import LocalDut


def controller(tmp_path, kind=RunContext):
    value = kind(SimpleNamespace(output=tmp_path / 'results', started_at=None, timeout_seconds=60))
    value.resources.reporting = Reporting(Sanitizer(), enabled=False)
    return value


def test_direct_mode_records_current_identity_without_preparing_or_installing_firmware(tmp_path, monkeypatch):
    value = controller(tmp_path, LocalDut)
    observed = LinuxIdentity('current-build', 'current-kernel', 'Desktop', 'aarch64', 'current-boot')
    monkeypatch.delenv('FONE_DUT_PASSWORD', raising=False)
    monkeypatch.setattr(local_ssh.LocalSsh, 'prepare', Mock())
    monkeypatch.setattr(value.dut.linux, 'identity', Mock(return_value=observed))
    prepare = Mock(side_effect=AssertionError('Local baseline must not prepare or install firmware'))
    monkeypatch.setattr(value.lab, 'ready', prepare)
    monkeypatch.setattr(value.lab, 'prepare', prepare)
    value.connect('192.0.2.1', 'user', 22)
    assert value.expected == observed.as_dict()
    assert value.resources.network == {'address': '192.0.2.1', 'username': 'user', 'port': 22}
    prepare.assert_not_called()
    value.close()


def test_windows_password_stays_outside_evidence_and_is_removed_after_use(tmp_path, monkeypatch):
    value = controller(tmp_path)
    value.resources.network = {'address': '192.0.2.1', 'username': 'user', 'port': 22}
    password = 'synthetic-private-login'
    transport = local_ssh.LocalSsh(value.resources, password=password)
    monkeypatch.setattr(local_ssh, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(local_ssh.shutil, 'which', lambda _: 'plink')
    def probe(argv, **kwargs):
        value.resources.known_hosts.write_text('192.0.2.1 ssh-ed25519 ' + base64.b64encode(b'synthetic-key').decode())
        assert password not in str(argv)
        return SimpleNamespace(returncode=255, stdout=b'No authentication attempted')
    monkeypatch.setattr(local_ssh.subprocess, 'run', probe)
    transport.prepare()
    argv = transport._argv('true')
    credential = Path(argv[argv.index('-pwfile') + 1])
    assert not credential.is_relative_to(value.resources.output)
    assert credential.read_text().strip() == password
    assert password not in str(argv)
    assert password in value.resources.secrets
    transport.close()
    assert not credential.exists()


def test_missing_host_key_fails_without_creating_a_password_file(tmp_path, monkeypatch):
    value = controller(tmp_path)
    value.resources.network = {'address': '192.0.2.1', 'username': 'user', 'port': 22}
    transport = local_ssh.LocalSsh(value.resources, password='synthetic-private-login')
    monkeypatch.setattr(local_ssh, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(local_ssh.shutil, 'which', lambda _: 'plink')
    monkeypatch.setattr(local_ssh.subprocess, 'run', Mock(return_value=SimpleNamespace(returncode=255)))
    with pytest.raises(Failure, match='host key'):
        transport.prepare()
    assert transport.private is None
    transport.close()


def test_failed_local_setup_still_closes_the_connection(tmp_path, monkeypatch):
    closed = []
    class BrokenLocal:
        def __init__(self, args):
            self.resources = SimpleNamespace()
        def connect(self, *args):
            raise Failure('synthetic connection failure')
        def close(self):
            closed.append(True)
    monkeypatch.setattr(fixtures, 'LocalDut', BrokenLocal)
    options = {'--dut-host': '192.0.2.1', '--dut-user': 'user', '--dut-port': 22,
               '--dut-identity': None, '--system-output': str(tmp_path), '--system-timeout-seconds': 600}
    item = SimpleNamespace(get_closest_marker=lambda name:
        SimpleNamespace(args=('linux',)) if name == 'fone_platform' else None)
    request = SimpleNamespace(session=SimpleNamespace(items=[item]),
                              config=SimpleNamespace(getoption=lambda name: options[name]))
    reporting = Reporting(Sanitizer(), enabled=False)
    fixture = fixtures._suite_controller.__wrapped__(request, reporting)
    with pytest.raises(Failure, match='synthetic connection failure'):
        next(fixture)
    assert closed == [True]
