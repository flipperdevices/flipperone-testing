"""Command timeouts, reply framing and SSH destinations, without a device."""
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from fone_testing.infrastructure.transports.commands import check_ssh_target, json_reply
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure

RUN = 'fone_testing.infrastructure.transports.commands.subprocess.run'


def context(tmp_path):
    ctx = RunContext(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=300))
    ctx.reporting = Reporting(Sanitizer(), enabled=False)
    return ctx


def test_timeout_keeps_partial_output_and_names_only_the_label(tmp_path):
    ctx = context(tmp_path)
    ctx.secrets.append('private-login')
    script = 'print("agent")\n' * 2000
    argv = ['ssh', 'user@192.0.2.10', 'python3', '-c', script]
    expired = subprocess.TimeoutExpired(argv, 45, output=b'first line\nlogin private-login\n')
    with patch(RUN, side_effect=expired), pytest.raises(CommandTimeout) as caught:
        ctx.commands.run(argv, 'inventory', timeout=45)
    assert str(caught.value) == 'inventory: no result within 45 seconds'
    assert isinstance(caught.value, Failure) and not isinstance(caught.value, ConnectionLost)
    # Neither the message nor a chained exception may carry the command line.
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    log = (tmp_path / 'inventory.log').read_text()
    assert log.startswith('COMMAND ssh ')
    assert 'first line' in log and 'private-login' not in log


def test_timeout_without_any_output_still_fails_with_the_short_message(tmp_path):
    ctx = context(tmp_path)
    with patch(RUN, side_effect=subprocess.TimeoutExpired(['fo', 'uart'], 25)):
        with pytest.raises(CommandTimeout, match='^mcu-uptime: no result within 25 seconds$'):
            ctx.commands.run(['fo', 'uart'], 'mcu-uptime', timeout=25)
    assert (tmp_path / 'mcu-uptime.log').read_text() == 'COMMAND fo uart\n'


def test_reboot_polling_treats_a_timeout_as_one_more_attempt(tmp_path):
    ctx = context(tmp_path)
    ctx.network = {'address': '192.0.2.10', 'username': 'user'}
    reply = b'{"BUILD_ID":"42","kernel":"kernel","profile":"Desktop","arch":"aarch64","boot_id":"new-boot"}'
    outcomes = [SimpleNamespace(returncode=0, stdout=b''), subprocess.TimeoutExpired(['ssh'], 60),
                SimpleNamespace(returncode=0, stdout=b''), SimpleNamespace(returncode=0, stdout=reply)]
    with patch(RUN, side_effect=outcomes), patch('fone_testing.domains.boot.operations.time.sleep'):
        observed = ctx.dut.boot.reboot({'BUILD_ID': '42', 'kernel': 'kernel', 'profile': 'Desktop'}, 'old-boot')
    assert observed.boot_id == 'new-boot'


def test_reply_is_the_last_line_after_the_ssh_banner():
    assert json_reply(b'Welcome to Flipper One\n{"status": "passed"}\n', 'probe') == {'status': 'passed'}


@pytest.mark.parametrize('output', [b'', b'\n', b'banner only', b'{broken}', b'[]', b'"text"', b'{"a": 1}\ntrailer',
                                    b'\xff\xfe'])
def test_missing_or_malformed_reply_is_a_failure_naming_the_command(output):
    with pytest.raises(Failure, match='^wifi-1: the last line of output is not a JSON object$'):
        json_reply(output, 'wifi-1')


def test_ssh_target_accepts_ip_literals_and_plain_account_names():
    check_ssh_target('192.0.2.10', 'user')
    check_ssh_target('2001:db8::1', '_svc-1')


@pytest.mark.parametrize('address,username,message', [
    ('dut.example', 'user', 'not a literal IP address'),
    ('', 'user', 'not a literal IP address'),
    (None, 'user', 'not a literal IP address'),
    ('192.0.2.10', '', 'Invalid SSH username'),
    ('192.0.2.10', 'user name', 'Invalid SSH username'),
    ('192.0.2.10', '-oProxyCommand=id', 'Invalid SSH username'),
    ('192.0.2.10', None, 'Invalid SSH username'),
])
def test_ssh_target_refuses_anything_else_as_a_failure(address, username, message):
    with pytest.raises(Failure, match=message):
        check_ssh_target(address, username)


def test_ssh_port_probe_reports_a_listener_and_its_absence_without_logging_in(tmp_path):
    import socket
    from fone_testing.infrastructure.transports.commands import Ssh
    ctx = context(tmp_path)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        ctx.network = {'address': '127.0.0.1', 'port': listener.getsockname()[1], 'username': 'user'}
        assert Ssh(ctx).accepts_connections() is True
        peer, _ = listener.accept()
        with peer:
            peer.settimeout(1)
            assert peer.recv(16) == b'', 'the probe sends nothing'
    assert Ssh(ctx).accepts_connections(timeout=0.5) is False
    ctx.network = None
    with pytest.raises(Failure, match='no prepared SSH lease'):
        Ssh(ctx).accepts_connections()
