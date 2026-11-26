"""Link identity, topology rejection and finite payload protocol regressions."""
import concurrent.futures
from contextlib import nullcontext
import hashlib
from http.client import HTTPConnection
import io
import json
import re
import shlex
import socket
import threading
from types import SimpleNamespace
from unittest import mock

import pytest

from fone_testing.domains.networking.links.client import NetworkLinks, load_topology
from fone_testing.infrastructure.transports.commands import Commands
from fone_testing.platforms.linux.scenarios import RESULT_READ, Scenarios, scenario_file
from fone_testing.runtime.errors import ConnectionLost, Failure
from tests.framework.fakes.scenario_loader import load
from tests.framework.fakes.scenario_shell import BANNER, ScenarioShell, split_guarded, split_output

agent = load('network_link')


def topology(tmp_path):
    identity, known = tmp_path / 'identity', tmp_path / 'known_hosts'
    identity.touch()
    known.touch()
    return {'address': '10.0.0.1', 'interface': 'flipusb0', 'subnet': '10.0.0.0/24',
            'usb_serial': 'dut123', 'peer': {'address': '10.0.0.2', 'interface': 'enx123',
            'host': '192.0.2.1', 'user': 'ci', 'identity': str(identity), 'known_hosts': str(known)}}


def test_explicit_topology_rejects_missing_resources_and_management_data_alias(tmp_path):
    with pytest.raises(ValueError, match='explicit reserved peer'):
        load_topology(None, 'usb')
    row = topology(tmp_path)
    path = tmp_path / 'topology.json'
    path.write_text(json.dumps({'usb': row}))
    assert load_topology(path, 'usb')['peer']['interface'] == 'enx123'
    row['peer']['host'] = row['peer']['address']
    path.write_text(json.dumps({'usb': row}))
    with pytest.raises(ValueError, match='management must be separate'):
        load_topology(path, 'usb')


@pytest.mark.parametrize('change', [
    lambda row: row.update(usb_serial=''),
    lambda row: row['peer'].update(address='10.0.1.2'),
    lambda row: row['peer'].update(known_hosts='/nonexistent/known_hosts'),
    lambda row: row['peer'].update(interface='enx0;bad'),
])
def test_topology_refuses_ambiguous_identity_untrusted_host_or_wrong_subnet(tmp_path, change):
    row = topology(tmp_path)
    change(row)
    path = tmp_path / 'topology.json'
    path.write_text(json.dumps({'usb': row}))
    with pytest.raises(ValueError):
        load_topology(path, 'usb')


def test_data_observation_rejects_route_over_management_interface():
    outputs = [json.dumps([{'addr_info': [{'local': '10.0.0.2'}]}]),
               json.dumps([{'dev': 'management0'}])]
    with mock.patch.object(agent, 'command', side_effect=outputs):
        with pytest.raises(RuntimeError, match='another interface'):
            agent.observe({'interface': 'usb0', 'address': '10.0.0.2', 'remote_address': '10.0.0.1'})


@pytest.mark.parametrize('pid', ['f12e', 'f12f', 'abcd'])
def test_usb_ncm_observes_both_endpoints_regardless_of_product_id(monkeypatch, tmp_path, pid):
    files = {
        'sys/class/net/flipusb0/carrier': '1',
        'sys/class/net/usbhost0/carrier': '1',
        'sys/devices/usb1/1-1/idVendor': '37c1',
        'sys/devices/usb1/1-1/idProduct': pid,
        'sys/devices/usb1/1-1/serial': 'dut123',
        'sys/kernel/config/usb_gadget/flipper/UDC': 'controller',
        'sys/kernel/config/usb_gadget/flipper/idVendor': '0x37c1',
        'sys/kernel/config/usb_gadget/flipper/idProduct': f'0x{pid}',
        'sys/kernel/config/usb_gadget/flipper/functions/ncm.usb0/ifname': 'flipusb0',
        'sys/kernel/config/usb_gadget/flipper/strings/0x409/serialnumber': 'dut123',
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    device = tmp_path / 'sys/devices/usb1/1-1/1-1:1.0'
    device.mkdir()
    driver = tmp_path / 'sys/bus/usb/drivers/cdc_ncm'
    driver.mkdir(parents=True)
    (device / 'driver').symlink_to(driver)
    (tmp_path / 'sys/class/net/usbhost0/device').symlink_to(device)
    monkeypatch.setattr(agent, 'Path',
                        lambda path: tmp_path / path.removeprefix('/') if isinstance(path, str) else path)

    endpoints = [('dut', 'flipusb0', '10.0.0.1', '10.0.0.2'),
                 ('peer', 'usbhost0', '10.0.0.2', '10.0.0.1')]
    for role, name, local, remote in endpoints:
        request = {'kind': 'usb', 'role': role, 'interface': name, 'usb_serial': 'dut123',
                   'address': local, 'remote_address': remote}
        outputs = [json.dumps([{'addr_info': [{'local': local}]}]), json.dumps([{'dev': name}])]
        with mock.patch.object(agent, 'command', side_effect=outputs):
            assert agent.observe(request)['usb_serial'] == 'dut123'


def test_truncated_tcp_payload_fails_and_nonce_changes_expected_bytes():
    reader = mock.Mock()
    reader.recv.side_effect = [b'ab', b'']
    with pytest.raises(RuntimeError, match='Truncated'):
        agent.receive(reader, 3)
    assert len(agent.payload('a' * 32, 'up')) == agent.SIZE
    assert agent.payload('a' * 32, 'up') != agent.payload('b' * 32, 'up')
    assert agent.payload('a' * 32, 'up') != agent.payload('a' * 32, 'down')


def passed(value):
    """The envelope network_link.py prints for a passed mode."""
    return {'status': 'passed', 'value': value, 'error': None, 'diagnostics': {}, 'steps': []}


def test_malformed_remote_output_is_not_success(tmp_path):
    run = mock.Mock(return_value=SimpleNamespace(returncode=0, stdout=b'warning: no output'))
    with pytest.raises(Failure, match='peer-observe: .*not a JSON object'):
        peer_links(tmp_path, run).peer('observe', {}, 'peer-observe')


NONCE = 'a' * 32
# The DUT's own bound on a link scenario; a listener's host timeout stays above it plus SSH and guard time.
ALARM = int(re.search(r'signal\.alarm\((\d+)\)', scenario_file('network_link').read_text()).group(1))
BSSID = '02:11:22:33:44:55'
# The value of a listener's or a peer client's passed envelope.
OUTCOME = {'nonce': NONCE, 'upload_bytes': agent.SIZE, 'download_bytes': agent.SIZE,
           'upload_sha256': 'up', 'download_sha256': 'down'}


def link_shell(nonce=NONCE):
    """A DUT whose link scenario observes, names its access point and serves one listener on port 58073."""
    def reply(launch, input, label):
        request = json.loads(input)
        assert request['nonce'] == nonce
        action = launch[3]
        value = {'observe': {'role': 'dut', 'bssid': BSSID}, 'ap-identity': {'bssid': BSSID, 'frequency': 2437}}
        return 0, BANNER + json.dumps(passed(value[action])).encode() + b'\n'

    def start(launch, input, label, path, process):
        assert json.loads(input)['nonce'] == nonce
        shell.files[path] = b'{"event":"ready","port":58073}\n'
    shell = ScenarioShell(reply=reply, start=start)
    return shell


def serve_client(shell, outcome=OUTCOME):
    """The client exchange: the DUT listener prints its result and ends."""
    path = split_output(shell.backgrounds()[-1].argv)[0]
    shell.files[path] += json.dumps(passed(outcome)).encode() + b'\n'
    shell.processes[-1].returncode = 0
    return outcome


def peer_client(shell):
    """The reserved peer's client reply: its own flat object with its own status, no envelope."""
    return {'status': 'passed', **serve_client(shell)}


def link_context(shell):
    ctx = SimpleNamespace(network=None, remote='/tmp/dut', shell=shell, reporting=None)
    ctx.dut = SimpleNamespace(scenarios=Scenarios(ctx))
    return ctx


def fixed_nonce(nonce=NONCE):
    return mock.patch('fone_testing.domains.networking.links.client.uuid.uuid4',
                      return_value=SimpleNamespace(hex=nonce))


def test_ssh_banner_does_not_hide_the_listener_status(tmp_path):
    shell = link_shell()
    links = NetworkLinks(link_context(shell), topology(tmp_path))
    with mock.patch.object(links, 'peer', side_effect=lambda mode, request, label:
                           peer_client(shell) if mode == 'client' else {}) as peer, fixed_nonce():
        assert links.verify('usb')['server'] == OUTCOME
    assert peer.call_args.args[1]['port'] == 58073
    # One delivery of the scenario file; no token-named helper, no removal step.
    assert [call.options['path'] for call in shell.uploads()] == ['/tmp/dut/scenarios/network_link.py']
    assert not [call for call in shell.runs() if 'rm' in call.argv]
    [listener] = shell.backgrounds()
    path = '/tmp/dut/scenarios/network-link-' + NONCE + '.1.out'
    assert (listener.label, listener.timeout, split_output(listener.argv)[0]) == ('network-link-' + NONCE, 45, path)
    assert listener.timeout >= ALARM + 10
    # The final read removed the result file; nothing of the case stays but the scenario file.
    assert shell.runs()[-1].argv == ['sh', '-c', RESULT_READ, 'fone-scenario-result', path]
    assert sorted(shell.files) == ['/tmp/dut/scenarios/network_link.py']


def station_router():
    station = {'address': '192.168.88.20/24', 'bssid': BSSID, 'dhcp_server': '192.168.88.1'}

    def station_exchange(port, nonce):
        assert (port, nonce) == (58073, NONCE)
        # The station's own result keeps its own status.
        return {'status': 'passed', **serve_client(router.shell), 'bssid': BSSID, 'dhcp_server': '192.168.88.1',
                'address': '192.168.88.20/24'}
    router = SimpleNamespace(require_station_fetch=lambda: None, station_exchange=station_exchange,
                             connect_station=lambda ssid, **options: dict(station))
    return router


def ap_topology():
    return {'interface': 'br-lan', 'wifi_interface': 'wlan0', 'address': '192.168.88.1', 'subnet': '192.168.88.0/24',
            'band': '2ghz', 'ssid': 'DUT', 'peer': {'type': 'mikrotik', 'security': 'wpa2'}}


@pytest.mark.parametrize('kind', ['usb', 'ap'])
def test_link_scenarios_launch_under_sudo(tmp_path, kind):
    shell = link_shell()
    if kind == 'usb':
        links = NetworkLinks(link_context(shell), topology(tmp_path))
        peer = mock.patch.object(links, 'peer', side_effect=lambda mode, request, label:
                                 peer_client(shell) if mode == 'client' else {})
    else:
        router = station_router()
        router.shell = shell
        links = NetworkLinks(link_context(shell), ap_topology(), router=router)
        peer = nullcontext()
    with peer, fixed_nonce():
        assert links.verify(kind)['server'] == OUTCOME
    runs = [split_guarded(call.argv) for call in shell.runs() if split_guarded(call.argv)]
    starts = [split_output(call.argv)[1] for call in shell.backgrounds()]
    launched = [guarded.launch[3] for guarded in runs + starts]
    # Each scenario call is refused once (the first in this root) or started; all under sudo.
    expected = ['observe', 'observe', 'server'] if kind == 'usb' else ['ap-identity', 'ap-identity', 'observe',
                                                                     'http-server']
    assert launched == expected
    assert all(guarded.sudo for guarded in runs + starts)
    assert all(call.argv[5:7] == ['sudo', '-n'] for call in shell.backgrounds())


def reserved_peer(tmp_path, *, observe=None, client=None, nonce=NONCE):
    """The branch without a router, with the real peer call over a fake SSH.

    The reserved lab peer does not run the source it is sent: it answers with its own helper's
    flat objects, the format before the reply envelope. ``observe`` is its observation;
    ``client(shell)`` gives its client reply as ``(returncode, reply)``. Returns the shell, the
    peer modes called and ``verify``.
    """
    shell = link_shell(nonce)
    ctx = link_context(shell)
    modes = []

    def run(argv, label, timeout, check, **shown):
        mode, request = shlex.split(argv[-1])[-2:]
        modes.append((mode, json.loads(request)['role']))
        if mode == 'observe':
            returncode, reply = 0, observe or {'role': 'peer'}
        else:
            returncode, reply = client(shell) if client else (0, peer_client(shell))
        return SimpleNamespace(returncode=returncode, stdout=json.dumps(reply).encode() + b'\n')
    ctx.commands = SimpleNamespace(run=run)

    def verify():
        with fixed_nonce(nonce):
            return NetworkLinks(ctx, topology(tmp_path)).verify('usb')
    return shell, modes, verify


def test_a_reserved_peer_transfer_passes_on_the_peers_flat_replies(tmp_path):
    _, modes, verify = reserved_peer(tmp_path)
    result = verify()
    assert modes == [('observe', 'peer'), ('client', 'peer')]
    assert result['client'] == {'status': 'passed', **OUTCOME} and result['server'] == OUTCOME
    assert result['observations'][1] == {'role': 'peer'}


# The reserved lab peer's own answers as the Nightly logs show them: its observation in run
# 45719639131 (95bb08b, red: "the reply is not a scenario envelope") and its client exchange in
# the Phase 6 run 45642222083 (green). Both are flat objects, though the command carried the source.
LAB_PEER_OBSERVE = {'interface': 'usb0', 'address': '10.0.0.2', 'route_device': 'usb0', 'carrier': '1',
                    'driver': 'cdc_ncm', 'usb_serial': '03A42A22C7712C63'}
LAB_PEER_CLIENT = {'status': 'passed', 'upload_bytes': 262144, 'download_bytes': 262144,
                   'upload_sha256': '0e48fdc6b382b768f0ee5f7ad4f55cd3f930387bd24c9a7ae6f55a54d83a5c75',
                   'download_sha256': '062f7718d79a9a9ea59d62ba8bf299543eb7fe45950772b018a002ccf9e3e757',
                   'nonce': 'f16596accb4e43868e2f0873a0e15d0d'}


def test_the_reserved_lab_peers_own_flat_replies_pass_the_transfer(tmp_path):
    exchange = {key: value for key, value in LAB_PEER_CLIENT.items() if key != 'status'}

    def client(shell):
        serve_client(shell, exchange)
        return 0, LAB_PEER_CLIENT
    _, modes, verify = reserved_peer(tmp_path, observe=LAB_PEER_OBSERVE, client=client,
                                     nonce=LAB_PEER_CLIENT['nonce'])
    result = verify()
    assert modes == [('observe', 'peer'), ('client', 'peer')]
    assert result['observations'][1] == LAB_PEER_OBSERVE
    assert result['client'] == LAB_PEER_CLIENT and result['server'] == exchange


@pytest.mark.parametrize('returncode,reply,message', [
    (1, {'status': 'failed', 'error': 'RuntimeError: Payload mismatch'},
     'Network peer helper failed: RuntimeError: Payload mismatch'),
    (0, {'status': 'failed', 'error': 'RuntimeError: Payload mismatch'},
     'Network peer helper failed: RuntimeError: Payload mismatch'),
    (1, {'status': 'passed', **OUTCOME}, 'Network peer helper failed: exit 1'),
], ids=['failed', 'failed-exit-0', 'exit-1'])
def test_a_failed_peer_client_fails_the_reserved_peer_transfer(tmp_path, returncode, reply, message):
    shell, modes, verify = reserved_peer(tmp_path, client=lambda shell: (returncode, reply))
    with pytest.raises(Failure) as raised:
        verify()
    assert type(raised.value) is Failure and str(raised.value) == message
    assert modes == [('observe', 'peer'), ('client', 'peer')]
    # The verdict comes from the peer: the DUT listener's result is never read, and the local ssh ended.
    assert not [call for call in shell.runs() if call.argv[:3] == ['sh', '-c', RESULT_READ]]
    assert shell.processes[-1].returncode == -15


@pytest.mark.parametrize('reply', [
    # The peer's client reply without its own status, and one shaped like an envelope: the peer
    # never answers an envelope, and the old reading takes it as a flat object without the fields.
    dict(OUTCOME), passed(OUTCOME),
], ids=['no-status', 'envelope'])
def test_a_peer_client_reply_without_its_passed_exchange_fails_the_transfer(tmp_path, reply):
    def client(shell):
        serve_client(shell)
        return 0, reply
    _, _, verify = reserved_peer(tmp_path, client=client)
    with pytest.raises(Failure) as raised:
        verify()
    assert str(raised.value) == 'Both endpoints did not confirm the same complete fresh TCP exchange'


FAILED_ENVELOPE = {'status': 'failed', 'value': None, 'error': 'RuntimeError: Data link has no carrier',
                   'diagnostics': {}, 'steps': []}


@pytest.mark.parametrize('returncode,reply,message', [
    # Read as the code before the envelope read them: a passed envelope and a ready event are
    # flat objects returned as they are, a failed envelope's error fails the helper.
    (0, passed({'role': 'peer'}), None),
    (0, {'event': 'ready', 'port': 58073}, None),
    (1, FAILED_ENVELOPE, 'Network peer helper failed: RuntimeError: Data link has no carrier'),
    (0, FAILED_ENVELOPE, 'Network peer helper failed: RuntimeError: Data link has no carrier'),
], ids=['passed-envelope', 'ready-event', 'failed-envelope', 'failed-envelope-exit-0'])
def test_a_peer_reply_shaped_like_an_envelope_is_read_as_a_flat_object(tmp_path, returncode, reply, message):
    output = BANNER + json.dumps(reply).encode() + b'\n'
    run = mock.Mock(return_value=SimpleNamespace(returncode=returncode, stdout=output))
    links = peer_links(tmp_path, run)
    if message is None:
        assert links.peer('observe', {}, 'peer-observe') == reply
        return
    with pytest.raises(Failure) as raised:
        links.peer('observe', {}, 'peer-observe')
    assert type(raised.value) is Failure and str(raised.value) == message


def test_link_scenario_reads_its_request_from_stdin_and_the_peer_from_argv(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(agent, 'signal', SimpleNamespace(alarm=seen.append))
    monkeypatch.setattr(agent, 'observe', lambda request: {'request': request})
    request = {'nonce': NONCE, 'interface': 'flipusb0'}
    # The DUT through the runner: only the action in argv, the request on stdin.
    monkeypatch.setattr(agent.sys, 'argv', ['network_link.py', 'observe'])
    monkeypatch.setattr(agent.sys, 'stdin', io.StringIO(json.dumps(request)))
    assert agent.main() == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == passed({'request': request})
    # The peer, sent the file as source: the request in argv, stdin not read.
    other = {**request, 'interface': 'enx123'}
    monkeypatch.setattr(agent.sys, 'argv', ['network_link.py', 'observe', json.dumps(other)])
    monkeypatch.setattr(agent.sys, 'stdin', io.StringIO('not a request'))
    assert agent.main() == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == passed({'request': other})
    assert seen == [35, 35]


def test_station_topology_reuses_broker_credentials(tmp_path):
    ap = {'interface': 'br-lan', 'wifi_interface': 'wlan0', 'address': '192.168.88.1',
          'subnet': '192.168.88.0/24', 'band': '2ghz', 'ssid': 'DUT',
          'peer': {'type': 'mikrotik', 'security': 'wpa2', 'psk_env': 'FONE_TEST_AP_PSK'}}
    path = tmp_path / 'topology.json'
    path.write_text(json.dumps({'ap': ap}))
    assert load_topology(path, 'ap') == ap
    ap['peer']['psk_env'] = 'GITHUB_TOKEN'
    path.write_text(json.dumps({'ap': ap}))
    with pytest.raises(ValueError, match='passphrase environment variable'):
        load_topology(path, 'ap')
    ap['peer'] = {'type': 'mikrotik', 'security': 'wpa2', 'psk_source': 'dut'}
    path.write_text(json.dumps({'ap': ap}))
    assert load_topology(path, 'ap') == ap
    del ap['ssid'], ap['band']
    path.write_text(json.dumps({'ap': ap}))
    assert load_topology(path, 'ap') == ap
    for peer in ({'psk_source': 'file'}, {'psk_source': 'dut', 'psk_env': 'FONE_TEST_AP_PSK'}):
        ap['peer'] = {'type': 'mikrotik', 'security': 'wpa2', **peer}
        path.write_text(json.dumps({'ap': ap}))
        with pytest.raises(ValueError, match='passphrase source'):
            load_topology(path, 'ap')


def test_terminating_background_ssh_preserves_the_actual_transfer_error(tmp_path):
    process = mock.Mock()
    process.poll.side_effect = [None, 255]
    commands = Commands(SimpleNamespace(output=tmp_path, reporting=None, env={}, secrets=[], remaining=lambda cap: cap))
    with mock.patch('subprocess.Popen', return_value=process):
        with pytest.raises(Failure, match='Payload mismatch') as raised:
            with commands.background(['ssh'], 'listener', 35):
                raise Failure('Payload mismatch')
    assert not isinstance(raised.value, ConnectionLost)
    process.terminate.assert_called_once()


@pytest.mark.parametrize('corrupt', [False, True])
def test_station_http_exchange_validates_every_chunk(monkeypatch, corrupt):
    listening = threading.Event()
    port = []
    nonce = 'a' * 32
    request = {'interface': 'lo', 'address': '127.0.0.1',
               'remote_address': '127.0.0.1', 'nonce': nonce}

    def print_status(text, **kwargs):
        port.append(json.loads(text)['port'])
        listening.set()

    monkeypatch.setattr(agent, 'bind_interface', lambda *_: None)
    with mock.patch('builtins.print', side_effect=print_status), \
            concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(agent.serve_http, request)
        assert listening.wait(3)
        for index in range(agent.SIZE // agent.HTTP_CHUNK):
            upload = (f'{nonce}u{index}:'.encode() * 512)[:agent.HTTP_CHUNK]
            download = (f'{nonce}d{index}:'.encode() * 512)[:agent.HTTP_CHUNK]
            conn = HTTPConnection('127.0.0.1', port[0], timeout=3)
            try:
                conn.request('POST', f'/{nonce}/{index}', b'x' + upload[1:] if corrupt else upload)
                response = conn.getresponse()
                if corrupt:
                    assert response.status == 422
                    with pytest.raises(RuntimeError, match='invalid station HTTP chunk'):
                        future.result(timeout=3)
                    return
                assert response.status == 200 and response.read() == download
            finally:
                conn.close()
        result = future.result(timeout=3)
        assert result['upload_bytes'] == result['download_bytes'] == agent.SIZE


def peer_links(tmp_path, run):
    context = SimpleNamespace(commands=SimpleNamespace(run=run), network=None, reporting=None)
    return NetworkLinks(context, topology(tmp_path))


def test_peer_ssh_loss_is_not_reported_as_dut_transport_loss(tmp_path):
    def run(argv, label, timeout, check, **shown):
        raise ConnectionLost('DUT SSH connection failed (exit 255)')
    with pytest.raises(Failure, match='peer SSH') as raised:
        peer_links(tmp_path, run).peer('observe', {}, 'peer-observe')
    assert not isinstance(raised.value, ConnectionLost)


def test_peer_helper_failure_reports_its_structured_error(tmp_path):
    # The peer helper's own flat failure.
    output = json.dumps({'status': 'failed', 'error': 'RuntimeError: Data link has no carrier'}).encode()
    run = mock.Mock(return_value=SimpleNamespace(returncode=1, stdout=output))
    with pytest.raises(Failure) as raised:
        peer_links(tmp_path, run).peer('observe', {}, 'peer-observe')
    assert type(raised.value) is Failure
    assert str(raised.value) == 'Network peer helper failed: RuntimeError: Data link has no carrier'
    assert run.call_args.kwargs['check'] is False


def test_finite_exchange_checks_both_direction_hashes_and_fresh_nonce(monkeypatch):
    """Exercise actual TCP framing, substituting only Linux-specific NIC binding."""
    listening = threading.Event()
    port = []
    def bind_local(stream, name, local):
        stream.bind((local, 0))
        stream.settimeout(3)
    def print_status(text, **kwargs):
        port.append(json.loads(text)['port'])
        listening.set()
    request = {'interface': 'lo', 'address': '127.0.0.1', 'remote_address': '127.0.0.1',
               'nonce': 'a' * 32}
    monkeypatch.setattr(agent, 'bind_socket', bind_local)
    with mock.patch('builtins.print', side_effect=print_status):
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(agent.serve, request)
            if not listening.wait(3):
                future.result(timeout=1)
                raise AssertionError('TCP listener did not start')
            client = agent.exchange({**request, 'port': port[0]})
            server = future.result(timeout=3)
    assert server == client
    assert server['upload_bytes'] == server['download_bytes'] == agent.SIZE
    assert server['upload_sha256'] == hashlib.sha256(agent.payload(request['nonce'], 'up')).hexdigest()
    assert server['download_sha256'] == hashlib.sha256(agent.payload(request['nonce'], 'down')).hexdigest()


def test_wrong_nonce_upload_is_rejected_by_actual_receiver(monkeypatch):
    listening = threading.Event()
    port = []
    def bind_local(stream, name, local):
        stream.bind((local, 0))
        stream.settimeout(2)
    def print_status(text, **kwargs):
        port.append(json.loads(text)['port'])
        listening.set()
    request = {'interface': 'lo', 'address': '127.0.0.1', 'remote_address': '127.0.0.1',
               'nonce': 'a' * 32}
    monkeypatch.setattr(agent, 'bind_socket', bind_local)
    with mock.patch('builtins.print', side_effect=print_status):
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(agent.serve, request)
            if not listening.wait(3):
                future.result(timeout=1)
                raise AssertionError('TCP listener did not start')
            with socket.create_connection(('127.0.0.1', port[0]), timeout=2) as stream:
                stream.sendall(agent.payload('b' * 32, 'up'))
            with pytest.raises(RuntimeError, match='upload payload mismatch'):
                future.result(timeout=3)


@pytest.mark.parametrize('options,accepted', [
    ('dhcp_server_identifier = 192.168.50.1', True),
    ('dhcp_server_identifier = 192.168.50.99', False),
    # Real `nmcli -g DHCP4.OPTION` output: one line, sorted, " | "-separated.
    ('broadcast_address = 192.168.50.255 | dhcp_lease_time = 3600 | '
     'dhcp_server_identifier = 192.168.50.1 | ip_address = 192.168.50.2', True),
    ('broadcast_address = 192.168.50.255 | dhcp_server_identifier = 192.168.50.99 | '
     'ip_address = 192.168.50.2', False),
    ('broadcast_address = 192.168.50.255 | ip_address = 192.168.50.2', False),
])
def test_ap_client_requires_its_lease_from_the_actual_dut(options, accepted):
    outputs = [json.dumps([{'addr_info': [{'local': '192.168.50.2'}]}]),
               json.dumps([{'dev': 'wlan0'}]), 'type managed',
               'Connected to 02:11:22:33:44:55 (on wlan0)\n\tfreq: 5180',
               'connection-uuid', 'auto', options]
    request = {'interface': 'wlan0', 'wifi_interface': 'wlan0', 'role': 'peer', 'kind': 'ap',
               'address': '192.168.50.2', 'remote_address': '192.168.50.1'}
    with mock.patch.object(agent, 'command', side_effect=outputs), mock.patch.object(agent, 'read_text', return_value='1'):
        if accepted:
            assert agent.observe(request)['dhcp_auto'] is True
        else:
            with pytest.raises(RuntimeError, match='DHCP lease'):
                agent.observe(request)


def test_dut_ap_must_advertise_the_declared_ssid():
    outputs = [json.dumps([{'addr_info': [{'local': '192.168.50.1'}]}]),
               json.dumps([{'dev': 'wlan0'}]),
               '\ttype AP\n\taddr 02:11:22:33:44:55\n\tchannel 36 (5180 MHz)\n\tssid wrong-network']
    request = {'interface': 'wlan0', 'wifi_interface': 'wlan0', 'role': 'dut', 'kind': 'ap',
               'address': '192.168.50.1', 'remote_address': '192.168.50.2', 'ssid': 'expected-network'}
    with mock.patch.object(agent, 'command', side_effect=outputs), mock.patch.object(agent, 'read_text', return_value='1'):
        with pytest.raises(RuntimeError, match='another SSID'):
            agent.observe(request)


AP_OUTPUT = b'''service router-lan-bridge active
service router-ap-5g failed
service router-ap-2g active
device wlxb06b11673af6:wifi:connected:Router Wi-Fi 2.4 GHz
device br-lan:bridge:connected:Router LAN Bridge
bridge br-lan           UP             192.168.50.1/24
country 00
radio wlxb06b11673af6 AP b0:6b:11:67:3a:f6 6 2437 FlipperOne 2GHz test
'''


def access_point(outputs):
    from fone_testing.domains.networking.links.client import AccessPoint
    replies = iter(outputs)
    context = SimpleNamespace(reporting=None, shell=SimpleNamespace(
        run=lambda *args, **kwargs: SimpleNamespace(stdout=next(replies))))
    return AccessPoint(context)


def test_router_access_point_passphrase_is_read_from_the_dut_without_masking_a_product_word():
    from fone_testing.domains.networking.links.client import AccessPoint
    secrets, calls = [], []

    def download(argv, destination, label, timeout=100):
        calls.append(argv)
        destination.write_bytes(reply)
    context = SimpleNamespace(reporting=SimpleNamespace(register_secret=secrets.append,
                                                        step=lambda title: nullcontext()),
                              shell=SimpleNamespace(download=download))
    reply = b'== Welcome to FlipperOne ==\nBoard: one\npsk profile-generated-key\n'
    assert AccessPoint(context).passphrase('wlan0') == 'profile-generated-key'
    assert secrets == [] and calls[0][-1] == 'wlan0'
    reply = b'== Welcome to FlipperOne ==\npsk \n'
    with pytest.raises(Failure, match='no WPA passphrase'):
        AccessPoint(context).passphrase('wlan0')


def test_router_access_point_state_names_the_radio_band_bridge_and_country():
    state = access_point([AP_OUTPUT]).started()
    assert state['access_points'] == [{
        'interface': 'wlxb06b11673af6', 'type': 'AP', 'bssid': 'b0:6b:11:67:3a:f6', 'channel': 6,
        'frequency': 2437, 'ssid': 'FlipperOne 2GHz test', 'band': '2ghz'}]
    assert state['services'] == {'router-lan-bridge': 'active', 'router-ap-5g': 'failed', 'router-ap-2g': 'active'}
    assert state['bridge'] == ['br-lan UP 192.168.50.1/24'] and state['country'] == '00'


def test_router_access_point_must_serve_the_requested_band(monkeypatch):
    from fone_testing.domains.networking.links import client
    clock = iter(range(0, 10000, 10))
    monkeypatch.setattr(client.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(client.time, 'sleep', lambda seconds: None)
    assert access_point([AP_OUTPUT]).started('2ghz')['access_points'][0]['channel'] == 6
    with pytest.raises(Failure, match='started no 5ghz access point'):
        access_point([AP_OUTPUT] * 50).started('5ghz')


def test_regulatory_country_is_confirmed_by_the_kernel():
    point = access_point([b'== Welcome ==\ncountry GB\n'])
    point.set_country('GB')
    with pytest.raises(Failure, match='did not accept regulatory country GB'):
        access_point([b'country 00\n']).set_country('GB')
    with pytest.raises(ValueError, match='Invalid regulatory country'):
        point.set_country('uk; reboot')


def test_the_second_band_replaces_the_default_access_point():
    from fone_testing.domains.networking.links.client import AccessPoint
    calls = []
    context = SimpleNamespace(reporting=None, shell=SimpleNamespace(
        run=lambda argv, *args, **kwargs: calls.append(argv[2:])))
    AccessPoint(context).serve_2ghz()
    assert [call[:3] for call in calls] == [
        ['systemctl', 'stop', 'router-ap-5g.service'],
        ['systemctl', 'reset-failed', 'router-ap-5g.service'],
        ['systemctl', 'start', 'router-ap-2g.service']]


def test_router_access_point_is_awaited_and_its_absence_is_a_failure(monkeypatch):
    from fone_testing.domains.networking.links import client
    clock = iter(range(0, 10000, 10))
    monkeypatch.setattr(client.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(client.time, 'sleep', lambda seconds: None)
    managed = b'service router-ap-5g activating\nradio wlan0 managed b0:6b:11:67:3a:f6 0 0 \n'
    assert access_point([managed, managed, AP_OUTPUT]).started()['access_points'][0]['band'] == '2ghz'
    with pytest.raises(Failure, match='started no access point'):
        access_point([managed] * 50).started()
