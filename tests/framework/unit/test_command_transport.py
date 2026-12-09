"""Command timeouts, reply framing and SSH destinations, without a device."""
from contextlib import contextmanager
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from fone_testing.infrastructure.transports.commands import check_ssh_target, json_reply, unwrap
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure

RUN = 'fone_testing.infrastructure.transports.commands.run_process'


def context(tmp_path):
    ctx = RunContext(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=300))
    ctx.resources.reporting = Reporting(Sanitizer(), enabled=False)
    return ctx


def test_background_command_cannot_start_after_the_run_deadline(tmp_path):
    ctx = context(tmp_path)
    ctx.resources.deadline = 0
    with patch('fone_testing.infrastructure.transports.commands.subprocess.Popen') as spawn:
        with pytest.raises(Failure, match='overall test deadline'):
            with ctx.resources.commands.background(['true'], 'expired-background', timeout=1):
                pytest.fail('Expired background command started')
        spawn.assert_not_called()


@pytest.mark.parametrize('body_failure', [False, True])
def test_background_timeout_stops_the_process_and_preserves_a_body_error(tmp_path, body_failure):
    ctx = context(tmp_path)
    expected = Failure if body_failure else CommandTimeout
    with pytest.raises(expected) as caught:
        with ctx.resources.commands.background(
                [sys.executable, '-c', 'import time;time.sleep(30)'], 'bounded-background', timeout=.1) as process:
            process.wait(timeout=3)
            if body_failure:
                raise Failure('Primary body failure')
    assert process.poll() is not None
    if body_failure:
        assert str(caught.value) == 'Primary body failure'
        assert any('background command exceeded' in note for note in caught.value.__notes__)


@pytest.mark.parametrize('transfer', [False, True])
def test_cleanup_has_a_bounded_timeout_after_the_run_deadline(tmp_path, transfer):
    ctx = context(tmp_path)
    ctx.resources.deadline = 0
    ctx.resources.quarantined = 'Restoration failed'
    with patch(RUN, return_value=SimpleNamespace(returncode=0, stdout=b'')) as run:
        command = ctx.resources.commands.transfer if transfer else ctx.resources.commands.run
        command(['true'], 'cleanup', timeout=7, purpose='cleanup')
        assert run.call_args.kwargs['timeout'] == 7
        assert ctx.resources.deadline == 0
        with pytest.raises(ValueError, match='positive finite'):
            command(['true'], 'unbounded-cleanup', timeout=None, purpose='cleanup')
        with pytest.raises(Failure, match='quarantined'):
            command(['true'], 'ordinary', timeout=7)
        assert run.call_count == 1


def test_timeout_keeps_partial_output_and_names_only_the_label(tmp_path):
    ctx = context(tmp_path)
    ctx.resources.secrets.append('private-login')
    script = 'print("agent")\n' * 2000
    argv = ['ssh', 'user@192.0.2.10', 'python3', '-c', script]
    expired = subprocess.TimeoutExpired(argv, 45, output=b'first line\nlogin private-login\n')
    with patch(RUN, side_effect=expired), pytest.raises(CommandTimeout) as caught:
        ctx.resources.commands.run(argv, 'inventory', timeout=45)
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
            ctx.resources.commands.run(['fo', 'uart'], 'mcu-uptime', timeout=25)
    assert (tmp_path / 'mcu-uptime.log').read_text() == 'COMMAND fo uart\n'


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
    ctx.resources.network = {'address': '192.0.2.10', 'username': 'user', 'port': 2222, 'password': 'private-login'}
    steps = []

    @contextmanager
    def command_step(title, parameters):
        steps.append((title, parameters))
        yield lambda name, value: None
    ctx.resources.reporting.command_step = command_step
    with patch(RUN, return_value=SimpleNamespace(returncode=0, stdout=b'')):
        ctx.resources.shell.run(['sudo', '-n', 'python3', '-c', 'print(1)' * 400], 'inventory', script='inventory.py')
        ctx.resources.shell.script('cd /r && true', 'preflight')
    assert steps == [
        ('Command inventory', {'command': 'inventory.py', 'via': 'ssh user@192.0.2.10 -p 2222, sudo, python3 -c',
                               'timeout_seconds': '60'}),
        ('Command preflight', {'command': 'cd /r && true', 'via': 'ssh user@192.0.2.10 -p 2222',
                               'timeout_seconds': '60'})]
    log = (tmp_path / 'inventory.log').read_text()
    assert log.startswith('COMMAND sshpass -e ssh ') and 'print(1)' in log and 'private-login' not in log


@pytest.mark.parametrize('mode', ['foreground', 'transfer', 'background'])
def test_command_deadline_owns_descendants_after_leader_exit(tmp_path, mode):
    import time
    ctx = context(tmp_path)
    marker = tmp_path / 'descendant-survived'
    child = 'import pathlib,sys,time;time.sleep(.6);pathlib.Path(sys.argv[1]).touch()'
    parent = ('import subprocess,sys,time;subprocess.Popen([sys.executable,"-c",sys.argv[1],sys.argv[2]],'
              'stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);' +
              ('' if mode == 'background' else 'time.sleep(30)'))
    argv = [sys.executable, '-c', parent, child, str(marker)]
    with pytest.raises(CommandTimeout):
        if mode == 'background':
            with ctx.resources.commands.background(argv, mode, .2) as process:
                process.wait(timeout=3)
                time.sleep(.8)
                assert not marker.exists()
        else:
            command = ctx.resources.commands.transfer if mode == 'transfer' else ctx.resources.commands.run
            command(argv, mode, timeout=.2)
    time.sleep(.65)
    assert not marker.exists()


def test_wifi_owner_cleanup_dispatches_after_global_deadline(tmp_path):
    import json
    from fone_testing.platforms.linux.wifi import WifiClient
    ctx = context(tmp_path)
    ctx.resources.deadline = 0
    ctx.resources.shell = SimpleNamespace(run=ctx.resources.commands.run)
    reply = {'status': 'passed', 'session': 'released', 'restoration': {
        'temporary_profiles_removed': 1, 'radio': 'enabled', 'autoconnect': 'yes'}}
    with patch(RUN, return_value=SimpleNamespace(returncode=0, stdout=json.dumps(reply).encode())) as run:
        assert WifiClient(ctx.resources)._restore({'begun': True, 'held': True, 'agent': '/owned/agent.py',
            'session': 'a' * 32, 'label': 'wifi', 'files': ['/owned/payload']}) == ([], False)
    assert [call.kwargs['timeout'] for call in run.call_args_list] == [120, 10]
