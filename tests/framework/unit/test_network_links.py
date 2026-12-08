"""Link identity, topology rejection and finite payload protocol regressions."""
import concurrent.futures
from contextlib import nullcontext
import hashlib
from http.client import HTTPConnection
import json
import socket
import threading
from types import SimpleNamespace
from unittest import mock

import pytest

from fone_testing.platforms.linux.remote import network_link as agent
from fone_testing.platforms.linux.network_links import NetworkLinks, load_topology
from fone_testing.infrastructure.transports.commands import Commands
from fone_testing.runtime.errors import ConnectionLost, Failure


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


def test_data_observation_returns_a_route_over_an_unexpected_interface():
    outputs = [json.dumps([{'addr_info': [{'local': '10.0.0.2'}]}]), json.dumps([{'dev': 'management0'}])]
    with mock.patch.object(agent, 'command', side_effect=outputs), mock.patch.object(agent, 'read_text', return_value='1'):
        value = agent.observe({'kind': 'usb', 'role': 'dut', 'interface': 'usb0',
                               'address': '10.0.0.2', 'remote_address': '10.0.0.1'})
    assert value['route_device'] == 'management0' and value['addresses'] == ['10.0.0.2']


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


def test_malformed_remote_output_is_not_success(tmp_path):
    run = mock.Mock(return_value=SimpleNamespace(returncode=0, stdout=b'warning: no output'))
    with pytest.raises(Failure, match='peer-observe: .*not a JSON object'):
        peer_links(tmp_path, run).peer('observe', {}, 'peer-observe')


def test_ssh_banner_does_not_hide_the_listener_status(tmp_path):
    banner = b'Welcome to Flipper One\n'
    shell = mock.MagicMock()
    shell.background.return_value.__enter__.return_value.poll.return_value = 0
    outcome = {'status': 'passed', 'nonce': 'a' * 32, 'upload_bytes': agent.SIZE,
               'download_bytes': agent.SIZE, 'upload_sha256': 'up', 'download_sha256': 'down'}
    shell.run.side_effect = [SimpleNamespace(stdout=b'{}'),
                             SimpleNamespace(stdout=banner + b'{"status":"listening","port":58073}\n'),
                             SimpleNamespace(stdout=banner + json.dumps(outcome).encode()),
                             SimpleNamespace(stdout=b'')]
    links = NetworkLinks(SimpleNamespace(network=None, remote='/tmp/dut', shell=shell, reporting=None),
                         topology(tmp_path))
    with mock.patch.object(links, 'peer', side_effect=[{}, outcome]) as peer, \
            mock.patch('fone_testing.platforms.linux.network_links.uuid.uuid4',
                       return_value=SimpleNamespace(hex=outcome['nonce'])):
        with links.connect('usb'):
            result = links.exchange()
            assert result['server'] == outcome
            assert result['nonce'] == outcome['nonce']
    assert peer.call_args.args[1]['port'] == 58073


def test_station_topology_uses_router_rest_credentials(tmp_path):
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
    from fone_testing.sdk import DeviceResources
    process = mock.Mock()
    process.pid = 12345
    process.poll.side_effect = [None, 255]
    commands = Commands(DeviceResources(output=tmp_path, timeout_seconds=100))
    with mock.patch('subprocess.Popen', return_value=process), mock.patch('os.killpg') as terminate:
        with pytest.raises(Failure, match='Payload mismatch') as raised:
            with commands.background(['ssh'], 'listener', 35):
                raise Failure('Payload mismatch')
    assert not isinstance(raised.value, ConnectionLost)
    assert terminate.call_args_list[0].args[0] == process.pid


@pytest.mark.parametrize('corrupt', [False, True])
def test_station_http_exchange_hashes_the_actual_received_chunks(monkeypatch, corrupt):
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
                assert response.status == 200 and response.read() == download
            finally:
                conn.close()
        result = future.result(timeout=3)
        assert result['upload_bytes'] == result['download_bytes'] == agent.SIZE
        expected = b''.join((f'{nonce}u{i}:'.encode() * 512)[:agent.HTTP_CHUNK] for i in range(16))
        assert (result['upload_sha256'] == hashlib.sha256(expected).hexdigest()) is not corrupt


def peer_links(tmp_path, run):
    context = SimpleNamespace(commands=SimpleNamespace(run=run))
    return NetworkLinks(context, topology(tmp_path))


def test_peer_ssh_loss_is_not_reported_as_dut_transport_loss(tmp_path):
    def run(argv, label, timeout, check, **shown):
        raise ConnectionLost('DUT SSH connection failed (exit 255)')
    with pytest.raises(Failure, match='peer SSH') as raised:
        peer_links(tmp_path, run).peer('observe', {}, 'peer-observe')
    assert not isinstance(raised.value, ConnectionLost)


def test_peer_helper_failure_reports_its_structured_error(tmp_path):
    output = json.dumps({'status': 'failed', 'error': 'RuntimeError: Data link has no carrier'}).encode()
    run = mock.Mock(return_value=SimpleNamespace(returncode=1, stdout=output))
    with pytest.raises(Failure, match='no carrier'):
        peer_links(tmp_path, run).peer('observe', {}, 'peer-observe')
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
    assert {key: server[key] for key in client} == client
    assert server['download_ack_sha256'] == client['download_sha256']
    assert server['upload_bytes'] == server['download_bytes'] == agent.SIZE
    assert server['upload_sha256'] == hashlib.sha256(agent.payload(request['nonce'], 'up')).hexdigest()
    assert server['download_sha256'] == hashlib.sha256(agent.payload(request['nonce'], 'down')).hexdigest()


def test_tcp_receiver_reports_the_actual_bytes_from_another_nonce(monkeypatch):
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
                downloaded = agent.receive(stream, agent.SIZE)
                stream.sendall(hashlib.sha256(downloaded).hexdigest().encode())
            value = future.result(timeout=3)
            assert value['upload_sha256'] == hashlib.sha256(agent.payload('b' * 32, 'up')).hexdigest()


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
def test_ap_client_reports_the_actual_dhcp_server(options, accepted):
    outputs = [json.dumps([{'addr_info': [{'local': '192.168.50.2'}]}]),
               json.dumps([{'dev': 'wlan0'}]), 'type managed',
               'Connected to 02:11:22:33:44:55 (on wlan0)\n\tfreq: 5180',
               'connection-uuid', 'auto', options]
    request = {'interface': 'wlan0', 'wifi_interface': 'wlan0', 'role': 'peer', 'kind': 'ap',
               'address': '192.168.50.2', 'remote_address': '192.168.50.1'}
    with mock.patch.object(agent, 'command', side_effect=outputs), mock.patch.object(agent, 'read_text', return_value='1'):
        value = agent.observe(request)
        assert value['ipv4_method'] == 'auto'
        assert (value['dhcp_servers'] == ['192.168.50.1']) == accepted


def test_dut_ap_reports_an_unexpected_advertised_ssid():
    outputs = [json.dumps([{'addr_info': [{'local': '192.168.50.1'}]}]),
               json.dumps([{'dev': 'wlan0'}]),
               '\ttype AP\n\taddr 02:11:22:33:44:55\n\tchannel 36 (5180 MHz)\n\tssid wrong-network']
    request = {'interface': 'wlan0', 'wifi_interface': 'wlan0', 'role': 'dut', 'kind': 'ap',
               'address': '192.168.50.1', 'remote_address': '192.168.50.2', 'ssid': 'expected-network'}
    with mock.patch.object(agent, 'command', side_effect=outputs), mock.patch.object(agent, 'read_text', return_value='1'):
        assert agent.observe(request)['ssid'] == 'wrong-network'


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
    from fone_testing.platforms.linux.network_links import AccessPoint
    replies = iter(outputs)
    context = SimpleNamespace(reporting=None, shell=SimpleNamespace(
        run=lambda *args, **kwargs: SimpleNamespace(stdout=next(replies))))
    return AccessPoint(context)


def test_router_access_point_passphrase_is_read_from_the_dut_without_masking_a_product_word():
    from fone_testing.platforms.linux.network_links import AccessPoint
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


def test_router_access_point_polling_returns_the_observed_band(monkeypatch):
    from fone_testing.platforms.linux import network_links as client
    clock = iter(range(0, 10000, 10))
    monkeypatch.setattr(client.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(client.time, 'sleep', lambda seconds: None)
    assert access_point([AP_OUTPUT]).started('2ghz')['access_points'][0]['channel'] == 6
    observed = access_point([AP_OUTPUT] * 50).started('5ghz')
    assert observed['access_points'][0]['band'] == '2ghz'


def test_regulatory_country_is_confirmed_by_the_kernel():
    point = access_point([b'== Welcome ==\ncountry GB\n'])
    point.set_country('GB')
    with pytest.raises(Failure, match='did not accept regulatory country GB'):
        access_point([b'country 00\n']).set_country('GB')
    with pytest.raises(ValueError, match='Invalid regulatory country'):
        point.set_country('uk; reboot')


def test_the_second_band_replaces_the_default_access_point():
    from fone_testing.platforms.linux.network_links import AccessPoint
    calls = []
    context = SimpleNamespace(reporting=None, shell=SimpleNamespace(
        run=lambda argv, *args, **kwargs: calls.append(argv[2:])))
    AccessPoint(context).serve_2ghz()
    assert [call[:3] for call in calls] == [
        ['systemctl', 'stop', 'router-ap-5g.service'],
        ['systemctl', 'reset-failed', 'router-ap-5g.service'],
        ['systemctl', 'start', 'router-ap-2g.service']]


def test_router_access_point_polling_returns_absence_when_the_wait_expires(monkeypatch):
    from fone_testing.platforms.linux import network_links as client
    clock = iter(range(0, 10000, 10))
    monkeypatch.setattr(client.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(client.time, 'sleep', lambda seconds: None)
    managed = b'service router-ap-5g activating\nradio wlan0 managed b0:6b:11:67:3a:f6 0 0 \n'
    assert access_point([managed, managed, AP_OUTPUT]).started()['access_points'][0]['band'] == '2ghz'
    assert access_point([managed] * 50).started()['access_points'] == []
