"""The DUT iperf3 server on the host side: limits before SSH, the plan on stdin, readiness, the host verdict."""
from contextlib import contextmanager
import json
import shlex
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from fone_testing.infrastructure.transports.commands import Ssh
from fone_testing.platforms.linux import workloads as linux_workloads
from fone_testing.platforms.linux.scenarios import SCENARIO_GUARD
from fone_testing.platforms.linux.tools import LAUNCH_GUARD
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure, LoadMonitoringFailed, NotLaunched
from tests.framework.fakes.frozen.stage_tools import host_iperf
from tests.framework.fakes.scenario_shell import split_guarded
from tests.framework.fakes.workload_bundle import fake_bundle
from tests.framework.unit.test_tools import OutcomeReporting, printed


ADDRESS = '192.0.2.10'
SERVER_ARGV = ['iperf3', '--server', '--one-off', '--bind', ADDRESS, '--port', '5207', '--json']
SERVER_DOCUMENT = {'start': {'test_start': {'duration': 60}},
                   'end': {'sum_received': {'seconds': 60.0, 'bytes': 7050000000, 'bits_per_second': 940000000}}}
BANNER = b'Welcome to Flipper One (serial 0123456789abcdef)\n'
READY = b'{"event": "ready", "port": 5207}\n'
LEASE = {'state': 'armed', 'stdout': 'socket'}
LEASE_STEP = 'Launcher lease: armed (socket)'
LAUNCHER = ['/usr/bin/python3', '-B', '/var/tmp/fone-run/scenarios/launcher.py', 'launch', 'network-server']
VIA = ['delivery check', 'bundle check', 'env PATH', 'python3', 'launcher.py launch network-server']
WAIT_STEP = 'Wait for the iperf3 server on the DUT to finish successfully'


def server_reply(document=SERVER_DOCUMENT, **changes):
    """The launcher's stage reply for a server stage that returned ``document`` as its log."""
    text = document if isinstance(document, str) else json.dumps(document)
    return {'stage': 'network-server', 'status': 'pass', 'host_verdict': 'iperf3-server',
            'steps': [{'title': shlex.join(SERVER_ARGV), 'status': 'passed'}],
            'output': {'network-server.log': text}, **changes}


def line(reply):
    """The envelope line the launcher prints for ``reply`` under an armed lease."""
    return printed(reply, LEASE)


class Server:
    """A background ssh as the host sees it: ``poll`` is ``status`` (None while alive), ``wait`` its exit."""

    def __init__(self, status=None, returncode=0, hangs=False):
        self.status, self.returncode, self.hangs = status, returncode, hangs

    def poll(self):
        return self.status

    def wait(self, timeout=None):
        if self.hangs:
            raise subprocess.TimeoutExpired('ssh', timeout)
        return self.returncode


class ServerShell:
    """The DUT shell for the server path: each background start takes the next ``(log bytes, Server)``.

    ``uploads`` keeps ``(remote path, label)`` of each delivered scenario file.
    """

    def __init__(self, output, starts):
        self.output, self.starts = output, list(starts)
        self.started, self.closed, self.uploads = [], [], []

    def upload(self, path, contents, label):
        self.uploads.append((str(path), label))

    @contextmanager
    def background(self, argv, label, timeout, *, input=None, shown=None, via=()):
        self.started.append({'argv': list(argv), 'label': label, 'timeout': timeout, 'input': input,
                             'shown': shown, 'via': list(via)})
        log, server = self.starts.pop(0)
        (self.output / (label + '.log')).write_bytes(b'COMMAND ssh ...\n' + log)
        try:
            yield server
        finally:
            # Commands.background's teardown: the local ssh ends here on every path.
            self.closed.append(label)

    def run(self, *args, **kwargs):
        raise AssertionError('the server path makes no foreground DUT call')


def started(reply, returncode=0):
    """A start whose launcher printed the ready line and, at the end, ``reply``."""
    return BANNER + READY + line(reply), Server(returncode=returncode)


def server_context(tmp_path, starts=(), reporting=None):
    tools = tmp_path / 'tools'
    fake_bundle(tools)
    ctx = RunContext(SimpleNamespace(output=tmp_path / 'run', started_at=None, timeout_seconds=300,
                                     tools_dir=str(tools)))
    ctx.remote = '/var/tmp/fone-run'
    ctx.network = {'address': ADDRESS, 'username': 'user'}
    ctx.reporting = reporting
    ctx.shell = ServerShell(ctx.output, starts)
    ctx.commands.run = Mock(side_effect=lambda argv, label, timeout=60, **kwargs: SimpleNamespace(
        returncode=0, stdout=host_iperf(argv)[1]))
    return ctx


@pytest.mark.parametrize(('bind', 'options'), [
    ('0.0.0.0', {}), ('::', {}), ('224.0.0.1', {}), ('dut.local', {}),
    (ADDRESS, {'port': 0}), (ADDRESS, {'port': 65536}), (ADDRESS, {'port': True}),
    (ADDRESS, {'seconds': 0}), (ADDRESS, {'seconds': 181}), (ADDRESS, {'seconds': '100'}),
], ids=['unspecified-v4', 'unspecified-v6', 'multicast', 'name', 'port-0', 'port-65536', 'port-bool',
        'seconds-0', 'seconds-181', 'seconds-text'])
def test_server_limits_raise_before_any_ssh_call(tmp_path, bind, options):
    ctx = server_context(tmp_path)
    with pytest.raises(ValueError):
        if options:
            ctx.dut.tools.iperf3.server(bind, **options)
        else:
            # The address comes from the lease: the transfer refuses it before starting anything.
            ctx.network['address'] = bind
            ctx.dut.ethernet.transfer('forward')
    assert ctx.shell.started == []
    ctx.commands.run.assert_not_called()


def test_server_accepts_160_seconds_for_a_120_second_client(tmp_path):
    ctx = server_context(tmp_path)
    command = ctx.dut.tools.iperf3.server(ADDRESS, port=5201, seconds=160)
    assert command == {'argv': ['iperf3', '--server', '--one-off', '--bind', ADDRESS, '--port', '5201', '--json'],
                       'timeout_seconds': 160, 'return_output': True, 'ready_tcp_port': 5201}
    assert ctx.dut.tools.iperf3.server('2001:db8::10', seconds=180)['timeout_seconds'] == 180


def test_transfer_starts_the_server_with_its_plan_on_stdin_and_waits_for_readiness(tmp_path):
    reporting = OutcomeReporting()
    ctx = server_context(tmp_path, [started(server_reply())], reporting=reporting)
    with patch.object(linux_workloads.time, 'sleep') as sleep:
        ctx.dut.ethernet.transfer('forward')
    # The ready line was already there: no wait, and the client ran after the start.
    sleep.assert_not_called()
    start, = ctx.shell.started
    plan = json.loads(start['input'])
    assert plan['commands'] == [{'argv': SERVER_ARGV, 'timeout_seconds': 100, 'return_output': True,
                                 'ready_tcp_port': 5207}]
    assert plan['host_verdict'] == 'iperf3-server'
    assert plan['monitored'] is True and plan['budget_seconds'] is None
    assert plan['output'] == '/var/tmp/fone-run/results'
    assert start['label'] == 'network-server-forward' and start['timeout'] == 100
    # The delivery check execs the bundle check, which execs the launcher scenario.
    assert start['argv'][:5] == ['sudo', '-n', 'sh', '-c', SCENARIO_GUARD]
    launch = split_guarded(start['argv']).launch
    assert launch[:3] == ['sh', '-c', LAUNCH_GUARD]
    assert launch[-5:] == LAUNCHER
    assert start['shown'] == SERVER_ARGV
    assert start['via'] == VIA
    # The report step `Start background command network-server-forward`: the tool, the launcher last in via.
    assert Ssh(ctx)._shown(start['argv'], shown=start['shown'], via=start['via']) == {
        'shown': SERVER_ARGV, 'via': ['ssh user@192.0.2.10', 'sudo', *VIA]}
    assert ctx.shell.uploads == []
    assert ctx.shell.closed == ['network-server-forward']
    (client, label), kwargs = ctx.commands.run.call_args
    assert label == 'iperf-forward' and '-R' not in client
    assert json.loads((ctx.output / 'iperf-forward.json').read_text())['end']['sum_sent']['bits_per_second']
    assert ctx.remote_created is True
    titles = [title for title, _ in reporting.steps]
    assert titles.index(shlex.join(SERVER_ARGV)) < titles.index(LEASE_STEP)
    assert all(error is None for _, error in reporting.steps)
    # The ready line and the ssh banner are parsed, never attached (D-19).
    assert not any('ready' in text or 'serial' in text for text in reporting.recorded)


def test_failed_server_stage_replays_its_step_before_the_failure(tmp_path):
    reporting = OutcomeReporting()
    error = 'Command exited 1: iperf3; see network-server.log'
    reply = server_reply(status='error', error=error,
                         steps=[{'title': shlex.join(SERVER_ARGV), 'status': 'failed', 'error': error}])
    ctx = server_context(tmp_path, [started(reply, returncode=1)], reporting=reporting)
    with pytest.raises(Failure) as caught:
        ctx.dut.ethernet.transfer('forward')
    assert (type(caught.value), str(caught.value)) == (Failure, 'Workload network-server failed: ' + error)
    steps = dict((title, outcome) for title, outcome in reporting.steps)
    assert steps[shlex.join(SERVER_ARGV)] == error
    title = json.dumps('DUT workload result')
    attached = reporting.recorded.index(title)
    assert reporting.recorded.index(json.dumps(shlex.join(SERVER_ARGV))) < attached
    # The lease is shown as a step of its own, closed before the stage's failure is raised.
    titles = [name for name, _ in reporting.steps]
    assert steps[LEASE_STEP] is None and titles.index(shlex.join(SERVER_ARGV)) < titles.index(LEASE_STEP)
    assert steps[WAIT_STEP] == 'Workload network-server failed: ' + error
    # Attached once, without the server's log, which only the host's parser reads.
    assert reporting.recorded.count(title) == 1
    document = json.loads(reporting.recorded[attached + 1])
    assert 'output' not in document['value'] and document['diagnostics'] == {'lease': LEASE}
    assert ctx.remote_created is True
    assert ctx.shell.closed == ['network-server-forward']


def run_transfer(tmp_path, reply, returncode=0):
    ctx = server_context(tmp_path, [started(reply, returncode)])
    with pytest.raises(Failure) as caught:
        ctx.dut.ethernet.transfer('forward')
    # The client ran: the server verdict comes after the transfer, and the ssh was ended.
    ctx.commands.run.assert_called_once()
    assert ctx.shell.closed == ['network-server-forward']
    return str(caught.value)


def test_server_reply_with_error_and_exit_zero_fails(tmp_path):
    # iperf3 exited 0, so the DUT stage passed; only its JSON says the test failed.
    document = {**SERVER_DOCUMENT, 'error': 'the client has unexpectedly closed the connection'}
    assert run_transfer(tmp_path, server_reply(document)) == (
        'iperf3 server error: the client has unexpectedly closed the connection')


def test_truncated_server_reply_fails(tmp_path):
    message = run_transfer(tmp_path, server_reply(truncated=True))
    assert message == 'iperf3 server reply exceeded the size cap; the transfer cannot be judged'


def test_server_reply_without_end_fails(tmp_path):
    message = run_transfer(tmp_path, server_reply({'start': SERVER_DOCUMENT['start']}))
    assert message == 'iperf3 server did not report a completed transfer'


@pytest.mark.parametrize('output', ['{"start": {', None], ids=['cut-json', 'no-output'])
def test_server_reply_that_is_not_json_fails(tmp_path, output):
    reply = server_reply('{"start": {') if output else {**server_reply(), 'output': {}}
    assert run_transfer(tmp_path, reply) == 'iperf3 server did not produce valid JSON'


def test_server_exit_before_readiness_fails_with_the_launcher_error_without_running_the_client(tmp_path):
    reporting = OutcomeReporting()
    error = 'TCP port 5207 already listens before iperf3 starts'
    reply = {'stage': 'network-server', 'status': 'error', 'error': error,
             'steps': [{'title': shlex.join(SERVER_ARGV), 'status': 'failed', 'error': error}]}
    ctx = server_context(tmp_path, [(BANNER + line(reply), Server(status=1, returncode=1))],
                         reporting=reporting)
    with pytest.raises(Failure) as caught:
        ctx.dut.ethernet.transfer('forward')
    # The launcher's own reason, not a generic one; its command is a step with its outcome.
    assert type(caught.value) is Failure
    assert str(caught.value) == 'Workload network-server failed: ' + error
    assert dict(reporting.steps)[shlex.join(SERVER_ARGV)] == error
    ctx.commands.run.assert_not_called()
    assert ctx.shell.closed == ['network-server-forward']
    # A reply exists only when the guard let the launcher run.
    assert ctx.remote_created is True


def test_monitoring_failure_before_readiness_marks_the_workloads_unsafe(tmp_path):
    # The first telemetry sample failed: no command ran, and the load gate must see it.
    reply = {'stage': 'network-server', 'status': 'error', 'error': 'DUT boot_id changed during the stage',
             'steps': [], 'telemetry': {'samples': 0, 'maximum_temperature_mc': None,
                                        'error': 'DUT boot_id changed during the stage'}}
    ctx = server_context(tmp_path, [(BANNER + line(reply), Server(status=1, returncode=1))])
    with pytest.raises(LoadMonitoringFailed, match='Workload monitoring failed: DUT boot_id changed'):
        ctx.dut.ethernet.transfer('forward')
    ctx.commands.run.assert_not_called()


@pytest.mark.parametrize('log', [BANNER, BANNER + line(server_reply())],
                         ids=['no-reply', 'passing-reply'])
def test_server_exit_before_readiness_without_a_launcher_error_says_so(tmp_path, log):
    # No reply at all (the connection's own failure), or a stage that passed without ever listening.
    ctx = server_context(tmp_path, [(log, Server(status=0, returncode=0))])
    with pytest.raises(Failure, match='network-server-forward: the server exited before it was ready'):
        ctx.dut.ethernet.transfer('forward')
    ctx.commands.run.assert_not_called()


def test_server_that_printed_ready_and_has_already_ended_is_ready(tmp_path):
    # The launcher prints the ready line only while its command runs; it may end before the host
    # looks (a one-off server whose client was quick). The log is read before the exit status.
    log, _ = started(server_reply())
    ctx = server_context(tmp_path, [(log, Server(status=0, returncode=0))])
    ctx.dut.ethernet.transfer('forward')
    ctx.commands.run.assert_called_once()
    assert ctx.shell.closed == ['network-server-forward']


def test_server_not_ready_in_time_fails(tmp_path):
    ctx = server_context(tmp_path, [(BANNER, Server(status=None))])
    started_at = time.monotonic()
    with patch.object(linux_workloads, 'READY_SECONDS', 0.3), \
            pytest.raises(Failure, match='network-server-forward: not ready within 0.3 s'):
        ctx.dut.ethernet.transfer('forward')
    # Polled until the bound, not past it.
    assert 0.3 <= time.monotonic() - started_at < 2
    ctx.commands.run.assert_not_called()
    assert ctx.shell.closed == ['network-server-forward']


def test_server_without_a_result_in_time_fails(tmp_path):
    log, _ = started(server_reply())
    ctx = server_context(tmp_path, [(log, Server(hangs=True))])
    with pytest.raises(Failure, match=r'network-server-forward: no result within \d'):
        ctx.dut.ethernet.transfer('forward')
    assert ctx.shell.closed == ['network-server-forward']


@pytest.mark.parametrize('second', ['ready', 'still-stale'])
@pytest.mark.parametrize('code', [97, 95])
def test_server_start_delivers_and_starts_once_more_after_the_bundle_check_fails(tmp_path, code, second):
    # A guard refused before the launcher started, so nothing was printed: 97 is the delivery
    # check (the launcher closure is uploaded), 95 the bundle check (dut.tools.ensure).
    stale = (b'', Server(status=code, returncode=code))
    ctx = server_context(tmp_path, [stale, started(server_reply()) if second == 'ready' else stale])
    with patch.object(ctx.dut.tools, 'ensure') as ensure:
        if second == 'ready':
            ctx.dut.ethernet.transfer('forward')
        else:
            missing = 'scenario files are' if code == 97 else 'workload bundle is'
            with pytest.raises(NotLaunched, match=f'^network-server-forward: the {missing} still not verified'):
                ctx.dut.ethernet.transfer('forward')
    assert ensure.call_count == (1 if code == 95 else 0)
    # Delivered under the stage's own label: no new command label.
    assert ctx.shell.uploads == ([] if code == 95 else [
        ('/var/tmp/fone-run/scenarios/launcher.py', 'network-server-forward'),
        ('/var/tmp/fone-run/scenarios/_watchdog.py', 'network-server-forward')])
    # The same start under the same label: no new command label, no new log file.
    first, again = ctx.shell.started
    assert first == again
    assert ctx.shell.closed == ['network-server-forward', 'network-server-forward']
    assert ctx.commands.run.call_count == (1 if second == 'ready' else 0)
