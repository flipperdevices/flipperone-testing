"""Command timeouts, reply framing and SSH destinations, without a device."""
from contextlib import contextmanager
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from fone_testing.infrastructure.transports.commands import check_ssh_target, json_reply, unwrap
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



def test_report_names_an_embedded_script_instead_of_repeating_it():
    from fone_testing.infrastructure.transports.commands import brief
    script = 'import json\n' + 'x = 1\n' * 5000
    shown = brief(script)
    assert brief('systemctl') == 'systemctl' and brief(7) == 7
    assert len(shown) < 260 and shown.startswith('import json') and f'{len(script)} characters, sha256 ' in shown
    assert brief(script) == shown and brief(script + 'y') != shown


@pytest.mark.parametrize('argv,script,shown,via', [
    (['sudo', '-n', 'systemctl', 'stop', 'unit'], None, ['systemctl', 'stop', 'unit'], ['sudo']),
    (['sudo', '-n', 'true'], None, ['true'], ['sudo']),
    (['sudo', '-n', 'env', 'PATH=/r/tools/bin:/usr/bin', 'LANG=C', 'python3', '/r/dut_runner.py', 'cpu'], None,
     ['dut_runner.py', 'cpu'], ['sudo', 'env PATH LANG', 'python3']),
    (['sudo', '-n', 'systemd-run', '--unit=u', '--on-active=2s', 'systemctl', 'reboot'], None,
     ['systemctl', 'reboot'], ['sudo', 'systemd-run --on-active=2s']),
    (['sudo', '-n', 'systemd-run', '--quiet', '--wait', '--pipe', '--unit=u', 'unshare', '--mount', '--propagation',
      'private', 'python3', '-B', '/r/user_update.py', 'create', '/r/u.json'], None,
     ['user_update.py', 'create', '/r/u.json'], ['sudo', 'systemd-run', 'unshare --mount', 'python3']),
    (['sudo', '-n', 'python3', '-B', '-c', 'print(1)', 'unit'], 'control.py', ['control.py', 'unit'],
     ['sudo', 'python3 -c']),
    # Unnamed inline source and shell scripts are shown as they are.
    (['python3', '-c', 'print(1)'], None, ['python3', '-c', 'print(1)'], []),
    (['sudo', '-n', 'sh', '-c', 'echo $1', 'sh', 'x'], None, ['sh', '-c', 'echo $1', 'sh', 'x'], ['sudo']),
    (['timeout', '180'], None, ['timeout', '180'], []),
])
def test_report_shows_the_command_without_its_launch_prefixes(argv, script, shown, via):
    assert unwrap(argv, script) == (shown, via)


def test_ssh_command_is_shown_as_the_remote_command_and_its_hop(tmp_path):
    ctx = context(tmp_path)
    ctx.network = {'address': '192.0.2.10', 'username': 'user', 'port': 2222, 'password': 'private-login'}
    steps = []

    @contextmanager
    def command_step(title, parameters):
        steps.append((title, parameters))
        yield lambda name, value: None
    ctx.reporting.command_step = command_step
    with patch(RUN, return_value=SimpleNamespace(returncode=0, stdout=b'')):
        ctx.shell.run(['sudo', '-n', 'python3', '-c', 'print(1)' * 400], 'inventory', script='inventory.py')
        ctx.shell.script('cd /r && true', 'preflight')
    assert steps == [
        ('Command inventory', {'command': 'inventory.py', 'via': 'ssh user@192.0.2.10 -p 2222, sudo, python3 -c',
                               'timeout_seconds': '60'}),
        ('Command preflight', {'command': 'cd /r && true', 'via': 'ssh user@192.0.2.10 -p 2222',
                               'timeout_seconds': '60'})]
    log = (tmp_path / 'inventory.log').read_text()
    assert log.startswith('COMMAND sshpass -e ssh ') and 'print(1)' in log and 'private-login' not in log


POPEN = 'fone_testing.infrastructure.transports.commands.subprocess.Popen'


def test_background_sends_its_input_on_stdin_and_closes_it(tmp_path):
    ctx = context(tmp_path)
    # Ends only at EOF: an input left open would hang it until the wait below expires.
    echo = [sys.executable, '-c', 'import sys; sys.stdout.write(sys.stdin.read())']
    with ctx.commands.background(echo, 'listener', 30, input=b'{"plan": 1}') as process:
        assert process.wait(timeout=5) == 0
    log = (tmp_path / 'listener.log').read_text()
    command, _, rest = log.partition('\n')
    assert command.startswith('COMMAND ') and rest == '{"plan": 1}'


def test_background_without_input_does_not_open_a_stdin_pipe(tmp_path):
    ctx = context(tmp_path)
    process = Mock()
    process.poll.return_value = 0
    with patch(POPEN, return_value=process) as popen:
        with ctx.commands.background(['true'], 'listener', 30):
            pass
    assert 'stdin' not in popen.call_args.kwargs
    process.stdin.write.assert_not_called()


# A short input fails when stdin is closed (its buffer is flushed), a long one already when written.
@pytest.mark.parametrize('size', [1, 8192], ids=['fails-on-close', 'fails-on-write'])
def test_background_input_to_a_process_that_already_exited_is_not_an_error(tmp_path, size):
    ctx = context(tmp_path)
    real = subprocess.Popen

    def exited(*args, **kwargs):
        # The reader of the pipe is gone before anything is written to it.
        process = real(*args, **kwargs)
        process.wait(timeout=5)
        return process

    with patch(POPEN, side_effect=exited):
        with ctx.commands.background([sys.executable, '-c', 'pass'], 'listener', 30,
                                     input=b'{"plan": 1}' * size) as process:
            assert process.poll() == 0
            assert process.stdin.closed
    # The input itself is never written to the log.
    assert (tmp_path / 'listener.log').read_text().count('\n') == 1


def test_transfer_timeout_is_a_command_timeout_naming_only_the_label(tmp_path):
    ctx = context(tmp_path)
    argv = [sys.executable, '-c', 'import time; time.sleep(30)', 'argument-marker']
    started = time.monotonic()
    # The bound is what is left of the run's deadline, at most 0.2 s.
    with pytest.raises(CommandTimeout, match=r'^workspace-download: no result within 0?\.\d+ seconds$') as caught:
        ctx.commands.transfer(argv, 'workspace-download', timeout=0.2)
    assert time.monotonic() - started < 5
    assert 'argument-marker' not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def _raise_value_error(stdout):
    raise ValueError('not a reply')


@pytest.mark.parametrize('facts,added', [
    (lambda stdout: {'lease': stdout.decode().strip(), 'second': 2}, [('lease', 'armed (fifo)'), ('second', 2)]),
    (_raise_value_error, []),
    (lambda stdout: ['lease', 'armed'], []),
], ids=['dict', 'raises', 'not-a-dict'])
def test_run_adds_late_facts_from_the_output(tmp_path, facts, added):
    ctx = context(tmp_path)
    late = []

    @contextmanager
    def command_step(title, parameters):
        yield lambda name, value: late.append((name, value))
    ctx.reporting.command_step = command_step
    completed = SimpleNamespace(returncode=3, stdout=b'armed (fifo)\n')
    with patch(RUN, return_value=completed):
        assert ctx.commands.run(['probe'], 'probe', check=False, facts=facts) is completed
    # A reporting fact never changes the command's result, and a failing one adds nothing.
    assert late == [('exit_code', 3), *added]
