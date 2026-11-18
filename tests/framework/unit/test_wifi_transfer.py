"""Wi-Fi station transfer across an access point interruption, with fake devices only.

Nothing here reaches a DUT or a router: the agent runs against recorded NetworkManager
and command calls, the controller against FakeBroker and FakeStationDut.
"""
import concurrent.futures
from contextlib import contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import uuid
from unittest import mock

from fone_testing.agents.linux import network_link
from fone_testing.agents.linux import wifi as agent
from fone_testing.domains.networking.wifi.client import PAYLOAD_BYTES, InterruptedTransfer, reference_digests
from fone_testing.infrastructure.equipment.mikrotik import MikroTik
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext as Suite
from tests.framework.fakes.wifi import FakeBroker, FakeStationDut


GATEWAY = '172.31.250.1'
SUBNET = '172.31.250.0/24'
BSSID = '02:00:00:00:00:01'
ROUTES = [{'dst': 'default', 'gateway': '10.0.0.1', 'dev': 'eth0'}]


def remap_run(monkeypatch, tmp_path):
    """Root-owned /run paths of the agent live in tmp_path; every other path is real."""
    (tmp_path / 'run/NetworkManager/system-connections').mkdir(parents=True)
    real = Path

    def path(value):
        if isinstance(value, str) and value.startswith('/run/'):
            return tmp_path / value.removeprefix('/')
        return real(value)
    monkeypatch.setattr(agent, 'Path', path)
    return real


class FakeNetworkManager:
    """Canned nmcli/ip replies for one managed Wi-Fi interface; records every call in order."""

    def __init__(self, *, routes=ROUTES, address='172.31.250.10', channel=6):
        self.calls = []
        self.active = 'user-uuid'
        self.profiles = {}
        self.routes = routes
        self.address = address
        self.channel = channel
        self.autoconnect = {}

    def nm(self, *args, timeout=15, check=True):
        self.calls.append(('nmcli', *args))
        if args == ('-t', '-f', 'DEVICE,TYPE', 'device'):
            return 'eth0:ethernet\nwlan0:wifi'
        if args == ('-g', 'GENERAL.NM-MANAGED', 'device', 'show', 'wlan0'):
            return 'yes'
        if args == ('radio', 'wifi'):
            return 'enabled'
        if args == ('-g', 'GENERAL.CON-UUID', 'device', 'show', 'wlan0'):
            return self.active
        if args == ('-g', 'GENERAL.AUTOCONNECT', 'device', 'show', 'wlan0'):
            return 'yes'
        if args[:2] == ('connection', 'load'):
            text = Path(args[2]).read_text()
            profile = Path(args[2]).name.removeprefix('fone-wifi-').removesuffix('.nmconnection')
            self.profiles[profile] = text
            return ''
        if args[:3] == ('connection', 'up', 'uuid'):
            self.active = args[3]
            return ''
        if args == ('-t', '--escape', 'no', '-f', 'IN-USE,BSSID,CHAN', 'device', 'wifi', 'list',
                    'ifname', 'wlan0', '--rescan', 'no'):
            return f'*:{BSSID}:{self.channel}'
        if args == ('-g', 'UUID', 'connection', 'show'):
            return '\n'.join(['user-uuid', *self.profiles])
        if args[:3] == ('connection', 'modify', '--temporary'):
            self.autoconnect[args[4]] = args[6]
            return ''
        if args[:2] == ('-g', 'connection.autoconnect'):
            return self.autoconnect.get(args[-1], 'no')
        return ''

    def command(self, argv, timeout=15, *, check=True):
        self.calls.append(tuple(argv))
        if argv == ['ip', '-j', '-4', 'route', 'show', 'default']:
            return json.dumps(self.routes)
        if argv[:5] == ['ip', '-j', '-4', 'address', 'show']:
            return json.dumps([{'addr_info': [{'local': self.address}]}])
        return ''


def scenario_request(**extra):
    ap = {'name': 'fone-wifi-1', 'ssid': 'FONE-test', 'band': '2ghz', 'security': 'wpa2',
          'passphrase': 'private-wifi-value', 'hidden': False, 'enabled': True, 'bssid': BSSID}
    return {'gateway': GATEWAY, 'subnet': SUBNET, 'aps': [ap], **extra}


def drive_agent(monkeypatch, fake, function, *args, uuids=()):
    monkeypatch.setattr(agent.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(agent, 'nm', fake.nm)
    monkeypatch.setattr(agent, 'command', fake.command)
    monkeypatch.setattr(agent, 'directed_scan', lambda interface, ap: {'status': 'visible', 'ssid': ap['ssid']})
    if uuids:
        monkeypatch.setattr(agent.uuid, 'uuid4', mock.Mock(side_effect=list(uuids)))
    return function(*args)


def test_existing_wifi_scenario_command_sequence_is_unchanged(monkeypatch, tmp_path):
    real = remap_run(monkeypatch, tmp_path)
    fake = FakeNetworkManager()
    token, profile = uuid.UUID(int=1), uuid.UUID(int=2)
    result = drive_agent(monkeypatch, fake, agent.run, scenario_request(), uuids=(token, profile))
    root = tmp_path / ('run/fone-wifi-' + token.hex)
    unit = 'fone-wifi-cleanup-' + token.hex
    connection = str(tmp_path / f'run/NetworkManager/system-connections/fone-wifi-{profile}.nmconnection')
    assert fake.calls == [
        ('nmcli', '-t', '-f', 'DEVICE,TYPE', 'device'),
        ('nmcli', '-g', 'GENERAL.NM-MANAGED', 'device', 'show', 'wlan0'),
        ('nmcli', 'radio', 'wifi'),
        ('nmcli', '-g', 'GENERAL.CON-UUID', 'device', 'show', 'wlan0'),
        ('nmcli', '-g', 'GENERAL.AUTOCONNECT', 'device', 'show', 'wlan0'),
        ('ip', '-j', '-4', 'route', 'show', 'default'),
        ('systemd-run', '--quiet', '--unit=' + unit, '--on-active=300s', '--timer-property=AccuracySec=1s',
         sys.executable, str(root / 'cleanup.py'), '--cleanup', str(root / 'state.json')),
        ('nmcli', 'radio', 'wifi', 'on'),
        ('nmcli', 'connection', 'load', connection),
        ('nmcli', 'connection', 'up', 'uuid', str(profile), 'ifname', 'wlan0'),
        ('nmcli', '-g', 'GENERAL.CON-UUID', 'device', 'show', 'wlan0'),
        ('nmcli', '-t', '--escape', 'no', '-f', 'IN-USE,BSSID,CHAN', 'device', 'wifi', 'list',
         'ifname', 'wlan0', '--rescan', 'no'),
        ('ip', '-j', '-4', 'address', 'show', 'dev', 'wlan0'),
        ('ping', '-I', 'wlan0', '-c', '3', '-W', '2', GATEWAY),
        ('ip', '-j', '-4', 'route', 'show', 'default'),
        ('nmcli', '-g', 'UUID', 'connection', 'show'),
        ('nmcli', 'connection', 'delete', 'uuid', str(profile)),
        ('nmcli', 'connection', 'up', 'uuid', 'user-uuid', 'ifname', 'wlan0'),
        ('nmcli', 'device', 'set', 'wlan0', 'autoconnect', 'yes'),
        ('nmcli', '-g', 'GENERAL.AUTOCONNECT', 'device', 'show', 'wlan0'),
        ('systemctl', 'stop', unit + '.timer'),
    ]
    assert set(result) == {'status', 'connections', 'scans', 'restoration'}
    assert result['status'] == 'passed'
    assert result['restoration'] == {'connection_uuid': 'user-uuid', 'radio': 'enabled', 'autoconnect': 'yes',
                                     'temporary_profiles_removed': 1}
    assert [row['bssid'] for row in result['connections']] == [BSSID]
    assert 'autoconnect=false' in fake.profiles[str(profile)]
    assert not root.exists()
    assert real(agent.__file__).is_file()


def test_controller_reference_matches_the_real_dut_listener(monkeypatch):
    nonce = 'b' * 32
    request = {'interface': 'lo', 'address': '127.0.0.1', 'remote_address': '127.0.0.1', 'nonce': nonce}
    listening, port = threading.Event(), []

    def print_status(text, **kwargs):
        port.append(json.loads(text)['port'])
        listening.set()

    monkeypatch.setattr(network_link, 'bind_interface', lambda *_: None)
    with mock.patch('builtins.print', side_effect=print_status), \
            concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(network_link.serve_http, request)
        assert listening.wait(3)
        for index in range(network_link.SIZE // network_link.HTTP_CHUNK):
            connection = HTTPConnection('127.0.0.1', port[0], timeout=3)
            try:
                connection.request('POST', f'/{nonce}/{index}',
                                   (f'{nonce}u{index}:'.encode() * 512)[:network_link.HTTP_CHUNK])
                assert connection.getresponse().status == 200
            finally:
                connection.close()
        result = future.result(timeout=3)
    assert reference_digests(nonce) == (result['upload_sha256'], result['download_sha256'])
    assert result['upload_bytes'] == result['download_bytes'] == PAYLOAD_BYTES
    other = reference_digests('c' * 32)
    assert other[0] != result['upload_sha256'] and other[1] != result['download_sha256']


PASSPHRASE = 'private-transfer-passphrase'


def controller(path):
    suite = Suite(SimpleNamespace(output=path, started_at=None, timeout_seconds=900))
    suite.reporting = Reporting(Sanitizer(), enabled=False)
    return suite


@contextmanager
def station_transfer(tmp_path, broker=None, **knobs):
    """A real WifiClient and MikroTik over FakeBroker and FakeStationDut."""
    suite = controller(tmp_path)
    log = []
    broker = broker or FakeBroker()
    dut = FakeStationDut(broker, log=log, **knobs)
    suite.shell = dut
    with MikroTik(broker, register_secret=suite.reporting.register_secret) as router:
        original = router.require_ap_exchange

        def require():
            log.append('prerequisite')
            return original()
        router.require_ap_exchange = require
        ap = router.create('FONE-transfer', passphrase=PASSPHRASE)
        yield SimpleNamespace(suite=suite, broker=broker, dut=dut, router=router, ap=ap, log=log)


def semantic(log):
    """The scenario order: the first prerequisite check, then every DUT and AP event except uploads."""
    return log[:1] + [event for event in log[1:] if event not in ('prerequisite', 'upload')]


def agent_calls(dut, mode=None):
    """Calls of the uploaded Wi-Fi agent; ``mode`` None selects the stdin-only begin call."""
    return [call for call in dut.calls if call['kind'] == 'run' and len(call['argv']) > 3
            and call['argv'][3].endswith('/wifi_client.py') and call['argv'][4:5] == ([mode] if mode else [])]


def test_transfer_passes_before_and_after_a_real_interruption(tmp_path):
    with station_transfer(tmp_path) as bench:
        transfer = bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
        assert bench.broker.owner == bench.router.token
    assert semantic(bench.log) == ['prerequisite', 'begin hold', 'exchange', 'ap-disabled', 'wait-down',
                                   'ap-enabled', 'wait-up', 'exchange', 'release']
    assert isinstance(transfer, InterruptedTransfer)
    first, second = transfer.first, transfer.second
    assert first.nonce != second.nonce
    for exchange in (first, second):
        assert (exchange.upload_sha256, exchange.download_sha256) == reference_digests(exchange.nonce)
        assert ((exchange.reference_upload_sha256, exchange.reference_download_sha256)
                == reference_digests(exchange.nonce))
        assert exchange.upload_bytes == exchange.download_bytes == 262144
    assert transfer.interruption.carrier != '1'
    assert transfer.after.bssid == transfer.before.bssid == bench.ap.bssid
    assert transfer.after.ssid == transfer.before.ssid == bench.ap.ssid
    # DHCP after the rejoin gave another address; the second exchange used it.
    assert first.address == transfer.before.address != transfer.after.address == second.address
    assert len(agent_calls(bench.dut, '--release')) == 1
    assert bench.broker.owner is None and bench.broker.aps == {}
    begins = agent_calls(bench.dut)
    assert len(begins) == 1
    for call in bench.dut.calls:
        assert PASSPHRASE not in json.dumps(call['argv'])
        if call is not begins[0] and call['stdin'] is not None:
            assert PASSPHRASE.encode() not in call['stdin']
    assert PASSPHRASE.encode() in begins[0]['stdin']
    # The uploaded link helper and the listener results are removed again.
    assert sorted(bench.dut.files) == [bench.suite.remote + '/wifi_client.py']
