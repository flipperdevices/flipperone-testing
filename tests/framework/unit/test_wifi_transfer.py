"""Wi-Fi station transfer across an access point interruption, with fake devices only.

Nothing here reaches a DUT or a router: the agent runs against recorded NetworkManager
and command calls, the controller against FakeBroker and FakeStationDut.
"""
import concurrent.futures
from contextlib import ExitStack, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import sys
import threading
from types import SimpleNamespace
import uuid
from unittest import mock

import pytest

from fone_testing.domains.networking.wifi import client as wifi_client
from fone_testing.domains.networking.wifi.client import PAYLOAD_BYTES, InterruptedTransfer, reference_digests
from fone_testing.infrastructure.equipment.mikrotik import MikroTik, RouterError
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext as Suite
from fone_testing.runtime.errors import ConnectionLost, Failure
from tests.framework.fakes.scenario_loader import load
from tests.framework.fakes.scenario_shell import BANNER, ScenarioShell, split_guarded, split_output
from tests.framework.fakes.wifi import FakeBroker, FakeStationDut

network_link = load('network_link')
agent = load('wifi')
# The DUT's own bound on the listener; its host timeout stays above it plus SSH and guard time.
ALARM = int(re.search(r'signal\.alarm\((\d+)\)', Path(network_link.__file__).read_text()).group(1))


GATEWAY = '172.31.250.1'
SUBNET = '172.31.250.0/24'
BSSID = '02:00:00:00:00:01'
ROUTES = [{'dst': 'default', 'gateway': '10.0.0.1', 'dev': 'eth0'}]


def remap_run(monkeypatch, tmp_path):
    """Root-owned /run and /sys paths of the agent live in tmp_path; every other path is real."""
    (tmp_path / 'run/NetworkManager/system-connections').mkdir(parents=True)
    real = Path

    def path(value):
        if isinstance(value, str) and value.startswith(('/run/', '/sys/')):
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
        self.bssid = BSSID
        self.autoconnect = {}
        self.refuse_autoconnect = False
        self.ping_fails = False
        self.clock = None
        self.rescans = []

    def nm(self, *args, timeout=15, check=True):
        self.calls.append(('nmcli', *args))
        if args[:3] == ('device', 'wifi', 'rescan'):
            self.rescans.append(self.clock[0] if self.clock else None)
            return ''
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
            return f'*:{self.bssid}:{self.channel}'
        if args == ('-g', 'UUID', 'connection', 'show'):
            return '\n'.join(['user-uuid', *self.profiles])
        if args[:3] == ('connection', 'modify', '--temporary'):
            self.autoconnect[args[4]] = args[6]
            return ''
        if args[:2] == ('-g', 'connection.autoconnect'):
            return 'no' if self.refuse_autoconnect else self.autoconnect.get(args[-1], 'no')
        return ''

    def command(self, argv, timeout=15, *, check=True):
        self.calls.append(tuple(argv))
        if argv[0] == 'ping' and self.ping_fails:
            raise RuntimeError('ping failed with exit 1')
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
    # The value of the passed envelope: its status is the envelope's.
    assert set(result) == {'connections', 'scans', 'restoration'}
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
def station_transfer(tmp_path, broker=None, log=None, **knobs):
    """A real WifiClient and MikroTik over FakeBroker and FakeStationDut."""
    suite = controller(tmp_path)
    log = [] if log is None else log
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


def agent_calls(dut, action):
    """Guarded starts of the Wi-Fi scenario with ``action``, a start the guard refused (97) included."""
    guarded = [(call, split_guarded(call['argv'])) for call in dut.calls if call['kind'] == 'run']
    return [call for call, launch in guarded if launch is not None and launch.launch[2].endswith('/scenarios/wifi.py')
            and launch.launch[3:] == [action]]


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
    assert len(agent_calls(bench.dut, 'release')) == 1
    assert bench.broker.owner is None and bench.broker.aps == {}
    # One join: the guard refuses the first start, the host delivers wifi.py, the same call runs once more.
    begins = agent_calls(bench.dut, 'join')
    assert len(begins) == 2
    uploads = [call['argv'] for call in bench.dut.calls if call['kind'] == 'upload']
    assert uploads.count([bench.suite.remote + '/scenarios/wifi.py']) == 1
    for call in bench.dut.calls:
        assert PASSPHRASE not in json.dumps(call['argv'])
        if call not in begins and call['stdin'] is not None:
            assert PASSPHRASE.encode() not in call['stdin']
    assert all(PASSPHRASE.encode() in call['stdin'] for call in begins)
    # Each listener result file is removed by its final read; the delivered scenario files stay.
    directory = bench.suite.remote + '/scenarios/'
    assert sorted(bench.dut.files) == [directory + 'network_link.py', directory + 'wifi.py']
    assert uploads.count([directory + 'network_link.py']) == 1 and len(uploads) == 2
    assert not [call for call in bench.dut.calls if call['kind'] == 'run' and 'rm' in call['argv']]
    # Two listeners through the runner, the first refused once and started again after the delivery.
    listeners = [call for call in bench.dut.calls if call['kind'] == 'background']
    label = listeners[0]['label'].removesuffix('-first-exchange')
    assert [(call['label'], split_output(call['argv'])[0]) for call in listeners] == [
        (label + '-first-exchange', directory + label + '-first-exchange.1.out'),
        (label + '-first-exchange', directory + label + '-first-exchange.2.out'),
        (label + '-second-exchange', directory + label + '-second-exchange.1.out')]
    for call, exchange in zip(listeners, (first, first, second)):
        guarded = split_output(call['argv'])[1]
        assert guarded.sudo and guarded.launch[2:] == [directory + 'network_link.py', 'http-server']
        # The request on stdin, without the held session's passphrase; the host bound above the DUT alarm.
        assert json.loads(call['stdin']) == {'interface': 'wlan0', 'address': exchange.address,
                                             'remote_address': GATEWAY, 'nonce': exchange.nonce}
        assert call['timeout'] == 45 and call['timeout'] >= ALARM + 10
        assert call['options']['shown'] == ['network_link.py', 'http-server']


def run_failing(tmp_path, match, **knobs):
    """Run the scenario that must fail; returns the bench and the raised error."""
    with pytest.raises(Failure, match=match) as raised:
        with station_transfer(tmp_path, **knobs) as bench:
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    assert bench.broker.owner is None and bench.broker.aps == {}
    return bench, raised.value


@pytest.mark.parametrize('exchange', [1, 2])
@pytest.mark.parametrize('direction', ['upload', 'download'])
def test_checksum_mismatch_fails_and_releases_the_dut(tmp_path, exchange, direction):
    bench, _ = run_failing(tmp_path, 'checksum', corrupt={(exchange, direction)})
    events = semantic(bench.log)
    assert events.count('exchange') == exchange
    # Nothing after the failed exchange except the release.
    assert events[events.index('exchange') if exchange == 1 else len(events) - 2:] == ['exchange', 'release']
    assert len(agent_calls(bench.dut, 'release')) == 1


def test_interruption_that_keeps_the_link_up_fails(tmp_path):
    bench, _ = run_failing(tmp_path, 'link did not go down while the access point was disabled.*stayed up',
                           sticky_link=True)
    assert semantic(bench.log) == ['prerequisite', 'begin hold', 'exchange', 'ap-disabled', 'wait-down', 'release']
    assert bench.dut.exchanges == 1
    assert len(agent_calls(bench.dut, 'release')) == 1


def test_dut_that_does_not_rejoin_fails(tmp_path):
    bench, _ = run_failing(tmp_path, 'DUT did not rejoin the same Wi-Fi network by itself.*did not rejoin',
                           never_returns=True)
    assert semantic(bench.log) == ['prerequisite', 'begin hold', 'exchange', 'ap-disabled', 'wait-down',
                                   'ap-enabled', 'wait-up', 'release']
    assert len(agent_calls(bench.dut, 'release')) == 1


@pytest.mark.parametrize('stage,knobs,match', [
    ('begin', {'fail_begin': True}, 'Wi-Fi scenario failed: '),
    ('first exchange', {'corrupt': {(1, 'upload')}}, 'checksum'),
    ('wait-down', {'sticky_link': True}, 'stayed up'),
    ('wait-up', {'never_returns': True}, 'did not rejoin'),
    ('second exchange', {'corrupt': {(2, 'download')}}, 'checksum'),
])
def test_failed_scenario_releases_dut_and_router(tmp_path, stage, knobs, match):
    bench, error = run_failing(tmp_path, match, **knobs)
    releases = agent_calls(bench.dut, 'release')
    assert len(releases) == 1
    reply = json.loads(bench.suite.output.joinpath(releases[0]['label'] + '.json').read_text())
    # session: absent is the expected reply only when the begin call did not hold a session.
    assert reply['value']['session'] == ('absent' if stage == 'begin' else 'released')
    assert 'restoration' not in str(error)


def test_absent_session_after_a_held_begin_is_a_restoration_failure(tmp_path):
    with pytest.raises(Failure, match='restoration') as raised:
        with station_transfer(tmp_path) as bench:
            release = bench.dut._release

            def expired(request):
                # As if the DUT timer had restored the settings before the release arrived.
                bench.dut.sessions.clear()
                return release(request)
            bench.dut._release = expired
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    assert raised.value.__cause__ is None
    assert bench.broker.owner is None


def test_cleanup_failure_is_reported_with_the_scenario_failure(tmp_path):
    bench, error = run_failing(tmp_path, 'stayed up.*restoration', sticky_link=True, fail_release=True)
    assert 'restoration failed' in str(error)
    assert isinstance(error.__cause__, Failure) and 'stayed up' in str(error.__cause__)
    assert len(agent_calls(bench.dut, 'release')) == 1
    bench, error = run_failing(tmp_path / 'passed', 'restoration', fail_release=True)
    # The scenario itself passed: the restoration failure alone fails it.
    assert bench.dut.exchanges == 2 and error.__cause__ is None
    assert 'checksum' not in str(error)


@pytest.mark.parametrize('flags,match', [({'ap_exchange': False}, 'ap-exchange operation.*docs/automation/wifi.md'),
                                         ({'fetch': False}, 'Fetch enabled in RouterOS Device Mode')])
def test_broker_without_ap_exchange_fails_before_touching_the_dut(tmp_path, flags, match):
    with pytest.raises(RouterError, match=match):
        with station_transfer(tmp_path, broker=FakeBroker(**flags)) as bench:
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    assert bench.dut.calls == []
    assert bench.broker.owner is None


class Clock(list):
    """A scenario log that moves the controller clock when a chosen DUT event happens.

    ``occurrence`` selects which appearance of the event moves the clock.
    """

    def __init__(self, event, seconds, occurrence=1):
        super().__init__()
        self.now, self.event, self.seconds = 0.0, event, seconds
        self.occurrence, self.seen = occurrence, 0

    def append(self, value):
        super().append(value)
        if value == self.event:
            self.seen += 1
            if self.seen == self.occurrence:
                self.now = self.seconds


@pytest.mark.parametrize('after,stage', [('begin hold', 'first exchange'), ('wait-down', 'wait-up'),
                                         ('wait-up', 'second exchange')])
def test_scenario_budget_expiry_fails_and_still_releases(tmp_path, monkeypatch, after, stage):
    clock = Clock(after, wifi_client.SCENARIO_SECONDS - 5)
    monkeypatch.setattr(wifi_client, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda _: None))
    with pytest.raises(Failure, match=f'budget of 240 s exhausted before {stage}'):
        with station_transfer(tmp_path, log=clock) as bench:
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    events = semantic(clock)
    assert events[events.index(after) + 1:][-1:] == ['release']
    assert len(agent_calls(bench.dut, 'release')) == 1
    # The release is outside the budget: it keeps its own cap.
    assert agent_calls(bench.dut, 'release')[0]['timeout'] == 120
    assert bench.broker.owner is None


@pytest.mark.parametrize('occurrence,stage', [(1, 'first exchange'), (2, 'second exchange')])
def test_exchange_that_ends_after_the_budget_fails_and_still_releases(tmp_path, monkeypatch, occurrence, stage):
    # The exchange itself succeeds, checksums included, but only after the deadline.
    clock = Clock('exchange', wifi_client.SCENARIO_SECONDS + 5, occurrence)
    monkeypatch.setattr(wifi_client, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda _: None))
    with pytest.raises(Failure, match=f'budget of 240 s exhausted during the {stage}') as raised:
        with station_transfer(tmp_path, log=clock) as bench:
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    assert 'checksum' not in str(raised.value)
    events = semantic(clock)
    assert events.count('exchange') == occurrence
    # Nothing follows the late exchange except the release.
    assert events[-2:] == ['exchange', 'release']
    assert len(agent_calls(bench.dut, 'release')) == 1
    assert bench.broker.owner is None


def test_a_failing_final_result_read_fails_the_exchange(tmp_path):
    bench, error = run_failing(tmp_path, '^wifi-transfer-[0-9a-f]{8}-1-first-exchange-result: exit 1: ',
                               fail_result=True)
    # The router finished the first exchange; the DUT's result was never read, so nothing
    # after it ran but the release, and the unread result file stays on the DUT.
    assert bench.dut.exchanges == 1 and error.__cause__ is None
    assert semantic(bench.log) == ['prerequisite', 'begin hold', 'exchange', 'release']
    assert len(agent_calls(bench.dut, 'release')) == 1
    [listener] = [call for call in bench.dut.calls if call['kind'] == 'background'][-1:]
    assert [path for path in bench.dut.files if path.endswith('.out')] == [split_output(listener['argv'])[0]]
    assert split_output(listener['argv'])[0].endswith('-first-exchange.2.out')


# The three recording sites collect a failed envelope (check=False): its file and attachment come
# before the verdict. A reply that is no envelope is a protocol error and raises all the same.
JOIN_FAILED = {'status': 'failed', 'value': None,
               'error': 'WifiFailure: connection 1: activation and DHCP: nmcli failed with exit 4 (ip-configuration)',
               'diagnostics': {'stage': 'connection 1: activation and DHCP'}, 'steps': []}


def recording(monkeypatch, suite):
    """Every reply file and attachment of the Wi-Fi client, in order: ``(kind, name, content)``."""
    events = []
    write = wifi_client.write_json

    def write_json(path, value):
        events.append(('file', path.name, value))
        write(path, value)
    monkeypatch.setattr(wifi_client, 'write_json', write_json)
    attach = suite.reporting.attach_json

    def attach_json(title, value):
        events.append(('attach', title, value))
        attach(title, value)
    suite.reporting.attach_json = attach_json
    return events


def joined(tmp_path, monkeypatch, returncode, reply):
    """``connect`` against a DUT whose join prints ``reply`` after the banner and exits ``returncode``."""
    suite = controller(tmp_path)
    suite.shell = ScenarioShell(reply=lambda launch, input, label: (
        returncode, BANNER + json.dumps(reply).encode() + b'\n'))
    events = recording(monkeypatch, suite)
    with MikroTik(FakeBroker(), register_secret=suite.reporting.register_secret) as router:
        ap = router.create('FONE-join', passphrase=PASSPHRASE)
        with pytest.raises(Failure) as raised:
            suite.dut.wifi.connect(ap)
    [label] = {call.label for call in suite.shell.runs()}
    return raised.value, events, label


def test_a_failed_join_writes_its_reply_file_and_attachment_before_the_verdict(tmp_path, monkeypatch):
    error, events, label = joined(tmp_path, monkeypatch, 1, JOIN_FAILED)
    assert type(error) is Failure and str(error) == 'Wi-Fi scenario failed: ' + JOIN_FAILED['error']
    assert re.fullmatch(r'wifi-[0-9a-f]{8}-1', label)
    # The last two records before the raise: the reply file, then its attachment.
    assert events[-2:] == [('file', label + '.json', JOIN_FAILED),
                           ('attach', 'Wi-Fi connections and restoration', JOIN_FAILED)]
    stored = json.loads((tmp_path / (label + '.json')).read_text())
    assert stored['status'] == 'failed' and stored['diagnostics']['stage'] == 'connection 1: activation and DHCP'


NOT_ENVELOPE = 'the reply is not a scenario envelope'


@pytest.mark.parametrize('returncode,reply,match', [
    # The flat replies of the scenario before the envelope, and a ready event.
    (0, {'status': 'passed', 'connections': [], 'scans': [], 'restoration': {}}, NOT_ENVELOPE),
    (0, {'status': 'held', 'session': 'a' * 32, 'connections': [], 'scans': []}, NOT_ENVELOPE),
    (0, {'event': 'ready', 'port': 40000}, NOT_ENVELOPE),
    (0, JOIN_FAILED, 'exit 0 contradicts the reply status failed'),
    (1, {**JOIN_FAILED, 'status': 'passed', 'value': {}, 'error': None}, 'exit 1 contradicts the reply status passed'),
], ids=['flat-passed', 'flat-held', 'ready-event', 'failed-exit-0', 'passed-exit-1'])
def test_a_join_reply_that_is_no_envelope_raises_although_failures_are_collected(tmp_path, monkeypatch,
                                                                                 returncode, reply, match):
    error, events, label = joined(tmp_path, monkeypatch, returncode, reply)
    assert type(error) is Failure and str(error) == f'{label}: {match}'
    # Nothing collected: no reply file, no reply attachment, no restoration.
    assert [event[:2] for event in events] == [('attach', 'Requested Wi-Fi connections')]
    assert list(tmp_path.glob('wifi-*.json')) == []


def flat_held(reply):
    """The held begin as the scenario printed it before the envelope."""
    return {'status': 'held', **{key: item for key, item in reply['value'].items() if key != 'held'}}


UNCONFIRMED_HOLD = '^Wi-Fi scenario failed: DUT helper failed$'


@pytest.mark.parametrize('change,match', [
    (lambda reply: {**reply, 'value': {key: item for key, item in reply['value'].items() if key != 'held'}},
     UNCONFIRMED_HOLD),
    (lambda reply: {**reply, 'value': {**reply['value'], 'held': 'true'}}, UNCONFIRMED_HOLD),
    (lambda reply: {**reply, 'value': {**reply['value'], 'session': 'b' * 32}}, UNCONFIRMED_HOLD),
    (flat_held, r'^wifi-transfer-[0-9a-f]{8}-1-begin: the reply is not a scenario envelope$'),
], ids=['no-held', 'held-not-true', 'other-session', 'flat-held'])
def test_a_begin_holds_only_with_value_held_and_the_requested_session(tmp_path, change, match):
    with pytest.raises(Failure, match=match) as raised:
        with station_transfer(tmp_path) as bench:
            reply = bench.dut._reply

            def begin(result):
                if result['status'] != 'held':
                    return reply(result)
                envelope = json.loads(reply(result).stdout.splitlines()[-1])
                return SimpleNamespace(returncode=0, stdout=json.dumps(change(envelope)).encode() + b'\n')
            bench.dut._reply = begin
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    assert type(raised.value) is Failure and raised.value.__cause__ is None
    # Nothing ran on an unconfirmed hold but the release, which restored the DUT.
    assert semantic(bench.log) == ['prerequisite', 'begin hold', 'release']
    [release] = agent_calls(bench.dut, 'release')
    assert json.loads((tmp_path / (release['label'] + '.json')).read_text())['value']['session'] == 'released'
    assert bench.broker.owner is None


def test_a_failed_listener_envelope_keeps_its_exchange_file_and_attachment(tmp_path, monkeypatch):
    failed = {'status': 'failed', 'value': None, 'error': 'RuntimeError: invalid station HTTP chunk',
              'diagnostics': {}, 'steps': []}
    with pytest.raises(Failure, match='^Wi-Fi payload checksum mismatch or incomplete exchange in the first '
                                      'exchange$') as raised:
        with station_transfer(tmp_path) as bench:
            events = recording(monkeypatch, bench.suite)
            serve = bench.dut.serve_fetch

            def serve_failing(address, port, nonce):
                # The router's fetch completes; the listener then prints a failed envelope and exits 1.
                stage = serve(address, port, nonce)
                listener = bench.dut.listeners[port]
                ready = bench.dut.files[listener['path']].splitlines()[0]
                bench.dut.files[listener['path']] = ready + b'\n' + json.dumps(failed).encode() + b'\n'
                listener['process'].returncode = 1
                return stage
            bench.dut.serve_fetch = serve_failing
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    assert type(raised.value) is Failure
    assert semantic(bench.log) == ['prerequisite', 'begin hold', 'exchange', 'release']
    [listener] = [call for call in bench.dut.calls if call['kind'] == 'background'][-1:]
    label = listener['label']
    assert label.endswith('-first-exchange')
    stored = json.loads((tmp_path / (label + '.json')).read_text())
    assert stored['dut'] == failed and stored['router']['status'] == 'passed'
    # The exchange file and its attachment, in that order, before the release that follows the verdict.
    names = [event[:2] for event in events]
    exchange_file = names.index(('file', label + '.json'))
    exchange_attach = names.index(('attach', 'Wi-Fi payload exchange'))
    release_file = names.index(('file', label.removesuffix('-first-exchange') + '-release.json'))
    assert exchange_file < exchange_attach < release_file
    assert events[exchange_attach][2]['dut'] == failed
    # The read removed the listener's result file.
    assert not [path for path in bench.dut.files if path.endswith('.out')]


def test_a_failed_listener_envelope_with_a_value_gives_no_exchange_values(tmp_path):
    # wifi.py's failures carry value null today; a failed reply with partial results must not
    # hand them to the verdict as if the exchange had passed.
    passed_values = {'nonce': 'a' * 32, 'upload_bytes': PAYLOAD_BYTES, 'download_bytes': PAYLOAD_BYTES}
    failed = {'status': 'failed', 'value': passed_values, 'error': 'RuntimeError: late failure', 'diagnostics': {},
              'steps': []}
    assert wifi_client.WifiClient._passed(failed) == {}
    assert wifi_client.WifiClient._passed({**failed, 'status': 'passed', 'error': None}) == passed_values
    with pytest.raises(Failure, match='^Wi-Fi payload checksum mismatch or incomplete exchange in the first '
                                      'exchange$'):
        with station_transfer(tmp_path) as bench:
            serve = bench.dut.serve_fetch

            def serve_failing(address, port, nonce):
                # The listener prints the passed exchange's own values in a failed envelope.
                stage = serve(address, port, nonce)
                listener = bench.dut.listeners[port]
                ready, final = bench.dut.files[listener['path']].splitlines()
                value = json.loads(final)['value']
                bench.dut.files[listener['path']] = ready + b'\n' + json.dumps({**failed, 'value': value}).encode()
                listener['process'].returncode = 1
                return stage
            bench.dut.serve_fetch = serve_failing
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)


@pytest.mark.parametrize('local', [255, -15], ids=['ssh-lost', 'transport-timer'])
@pytest.mark.parametrize('outcome', ['passed', 'failed'])
def test_a_listener_whose_local_ssh_ended_on_its_own_keeps_its_exchange_file(tmp_path, monkeypatch, local, outcome):
    failed = {'status': 'failed', 'value': None, 'error': 'RuntimeError: invalid station HTTP chunk',
              'diagnostics': {}, 'steps': []}
    finals = []
    with ExitStack() as raises:
        if outcome == 'failed':
            raises.enter_context(pytest.raises(Failure, match='^Wi-Fi payload checksum mismatch or incomplete '
                                                              'exchange in the first exchange$'))
        with station_transfer(tmp_path) as bench:
            events = recording(monkeypatch, bench.suite)
            serve = bench.dut.serve_fetch

            def serve_then_end(address, port, nonce):
                # The listener writes its whole envelope; then the local ssh ends with its own status.
                stage = serve(address, port, nonce)
                listener = bench.dut.listeners[port]
                if outcome == 'failed':
                    ready = bench.dut.files[listener['path']].splitlines()[0]
                    bench.dut.files[listener['path']] = ready + b'\n' + json.dumps(failed).encode() + b'\n'
                finals.append(json.loads(bench.dut.files[listener['path']].splitlines()[-1]))
                listener['process'].returncode = local
                return stage
            bench.dut.serve_fetch = serve_then_end
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    label = [call['label'] for call in bench.dut.calls if call['kind'] == 'background'][0]
    assert label.endswith('-first-exchange')
    # The listener's envelope is the evidence: its exchange file and attachment are written.
    stored = json.loads((tmp_path / (label + '.json')).read_text())
    assert stored['dut'] == finals[0] and stored['dut']['status'] == outcome
    assert ('attach', 'Wi-Fi payload exchange') in [event[:2] for event in events]
    assert len(finals) == (1 if outcome == 'failed' else 2)


def lost_connection(tmp_path, match, *points):
    """Run the scenario with the DUT SSH transport gone at ``points``; it must raise ConnectionLost."""
    # The recovery hooks look only at the raised exception: a plain Failure would
    # let the next case reuse the stale DUT address.
    with pytest.raises(ConnectionLost, match=match) as raised:
        with station_transfer(tmp_path, connection_lost=points) as bench:
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    assert bench.broker.owner is None and bench.broker.aps == {}
    return bench, raised.value


def test_connection_lost_in_scenario_and_cleanup_stays_connection_lost(tmp_path):
    bench, error = lost_connection(tmp_path, 'exit 255.*restoration.*exit 255', 'wait-down', 'release')
    assert isinstance(error.__cause__, ConnectionLost)
    assert semantic(bench.log) == ['prerequisite', 'begin hold', 'exchange', 'ap-disabled']
    assert len(agent_calls(bench.dut, 'release')) == 1


def test_connection_lost_in_scenario_with_clean_restoration_stays_connection_lost(tmp_path):
    bench, error = lost_connection(tmp_path, 'exit 255', 'wait-down')
    assert 'restoration' not in str(error)
    assert semantic(bench.log)[-1] == 'release'


def test_connection_lost_only_during_cleanup_is_connection_lost(tmp_path):
    bench, error = lost_connection(tmp_path, 'restoration.*exit 255', 'release')
    # The scenario itself passed.
    assert bench.dut.exchanges == 2 and error.__cause__ is None


def test_connection_lost_while_reading_the_listener_keeps_its_type(tmp_path):
    # The first read of the listener's result file finds the transport gone.
    bench, error = lost_connection(tmp_path, '^DUT SSH connection failed \\(exit 255\\)', 'cat')
    assert bench.dut.exchanges == 0 and 'restoration' not in str(error)
    assert semantic(bench.log)[-1] == 'release'
    assert len(agent_calls(bench.dut, 'release')) == 1


def test_connection_lost_during_cleanup_wins_over_another_scenario_failure(tmp_path):
    with pytest.raises(ConnectionLost, match='stayed up.*restoration.*exit 255') as raised:
        with station_transfer(tmp_path, sticky_link=True, connection_lost={'release'}) as bench:
            bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    assert type(raised.value.__cause__) is Failure and 'stayed up' in str(raised.value.__cause__)
    assert bench.broker.owner is None


def test_failures_without_a_lost_connection_do_not_claim_one(tmp_path):
    for index, knobs in enumerate(({'sticky_link': True, 'fail_release': True}, {'fail_release': True},
                                   {'fail_result': True}, {'sticky_link': True})):
        _, error = run_failing(tmp_path / str(index), '.', **knobs)
        assert type(error) is Failure, knobs


def test_stage_timeouts_are_capped_by_the_time_left(tmp_path, monkeypatch):
    clock = Clock('begin hold', 200)
    monkeypatch.setattr(wifi_client, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda _: None))
    with station_transfer(tmp_path, log=clock) as bench:
        bench.suite.dut.wifi.transfer_across_interruption(bench.ap)
    begin, down, up = (agent_calls(bench.dut, action)[-1] for action in ('join', 'wait-down', 'wait-up'))
    assert begin['timeout'] == 150
    assert json.loads(down['stdin'])['timeout'] == 30
    # 40 s were left when the rejoin wait started: less than its 90 s cap.
    assert json.loads(up['stdin'])['timeout'] == 40


def held_session(monkeypatch, tmp_path, fake=None, clock=None):
    """A real held run of the agent; returns the fake NetworkManager, the session token and its root."""
    remap_run(monkeypatch, tmp_path)
    fake = fake or FakeNetworkManager()
    session = uuid.uuid4().hex
    result = drive_agent(monkeypatch, fake, agent.run, scenario_request(hold=True, session=session))
    assert result['held'] is True and result['session'] == session
    if clock is not None:
        fake.clock = clock

        def sleep(seconds):
            clock[0] += seconds
        monkeypatch.setattr(agent, 'time', SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    return fake, session, tmp_path / ('run/fone-wifi-' + session)


def test_agent_wait_down_requires_carrier_loss(monkeypatch, tmp_path):
    clock = [0.0]
    fake, session, _ = held_session(monkeypatch, tmp_path, clock=clock)
    monkeypatch.setattr(agent, 'carrier', lambda interface: '1')
    with pytest.raises(agent.WifiFailure, match='stayed up for 5 seconds') as failure:
        agent.wait_link({'session': session, 'timeout': 5}, 'down')
    assert 5 <= clock[0] < 6
    diagnostics = failure.value.diagnostics
    assert diagnostics['carrier'] == '1' and diagnostics['bssid'] == BSSID.lower()
    assert set(diagnostics) == {'carrier', 'active_connection', 'bssid', 'device_state'}
    assert 'private-wifi-value' not in str(failure.value) + json.dumps(diagnostics)
    clock[0] = 0.0
    values = iter(['1', '1', '0'])
    monkeypatch.setattr(agent, 'carrier', lambda interface: next(values))
    result = agent.wait_link({'session': session, 'timeout': 5}, 'down')
    assert result['link'] == 'down' and result['carrier'] == '0'
    assert result['seconds'] == pytest.approx(0.4)
    # An unreadable carrier file (interface down or gone) is no carrier.
    monkeypatch.undo()
    remap_run(monkeypatch, tmp_path / 'sysfs')
    assert agent.carrier('wlan0') == '0'
    (tmp_path / 'sysfs/sys/class/net/wlan0').mkdir(parents=True)
    (tmp_path / 'sysfs/sys/class/net/wlan0/carrier').write_text('1\n')
    assert agent.carrier('wlan0') == '1'


def test_agent_wait_up_requires_same_network_without_activation_command(monkeypatch, tmp_path):
    broken = {'another BSSID': lambda fake: setattr(fake, 'bssid', '02:00:00:00:00:99'),
              'another active profile': lambda fake: setattr(fake, 'active', 'other-uuid'),
              'address outside the subnet': lambda fake: setattr(fake, 'address', '192.168.1.5'),
              'another band': lambda fake: setattr(fake, 'channel', 36)}
    for index, (name, change) in enumerate(broken.items()):
        clock = [0.0]
        fake, session, _ = held_session(monkeypatch, tmp_path / str(index), clock=clock)
        monkeypatch.setattr(agent, 'carrier', lambda interface: '1')
        begin_calls = len(fake.calls)
        change(fake)
        with pytest.raises(agent.WifiFailure, match='did not rejoin the same network within 25 seconds') as failure:
            agent.wait_link({'session': session, 'timeout': 25}, 'up')
        assert fake.rescans == [10, 20], name
        assert failure.value.diagnostics['rescan_requests'] == 2, name
        assert 'private-wifi-value' not in str(failure.value) + json.dumps(failure.value.diagnostics)
        waited = fake.calls[begin_calls:]
        assert not [call for call in waited if call[1:3] == ('connection', 'up')], name
        assert not [call for call in waited if call[0] == 'ping'], name

    # The same network: passes only after the gateway ping and the route comparison.
    clock = [0.0]
    fake, session, _ = held_session(monkeypatch, tmp_path / 'same', clock=clock)
    profile = fake.active
    begin_calls = len(fake.calls)
    fake.address = '172.31.250.11'
    result = agent.wait_link({'session': session, 'timeout': 30}, 'up')
    assert result['link'] == 'up' and result['rescan_requests'] == 0
    assert result['connection'] == {'ssid': 'FONE-test', 'security': 'wpa2', 'band': '2ghz', 'bssid': BSSID,
                                    'interface': 'wlan0', 'address': '172.31.250.11', 'channel': 6,
                                    'seconds': 0.0, 'gateway_ping': 'passed', 'default_route_unchanged': True}
    waited = fake.calls[begin_calls:]
    assert waited[-2:] == [('ping', '-I', 'wlan0', '-c', '3', '-W', '2', GATEWAY),
                           ('ip', '-j', '-4', 'route', 'show', 'default')]
    assert not [call for call in waited if call[1:3] == ('connection', 'up')]
    assert fake.active == profile
    fake.routes = [{'dst': 'default', 'gateway': GATEWAY, 'dev': 'wlan0'}]
    with pytest.raises(agent.WifiFailure, match='default route'):
        agent.wait_link({'session': session, 'timeout': 30}, 'up')
    fake.routes, fake.ping_fails = ROUTES, True
    with pytest.raises(agent.WifiFailure, match='gateway did not answer'):
        agent.wait_link({'session': session, 'timeout': 30}, 'up')


def test_agent_wait_ignores_an_observation_that_completes_after_its_window(monkeypatch, tmp_path):
    # Rejoin: the matching observation itself takes 8 s of a 5 s window.
    clock = [0.0]
    fake, session, _ = held_session(monkeypatch, tmp_path, clock=clock)
    monkeypatch.setattr(agent, 'carrier', lambda interface: '1')
    observe = agent.observe_link

    def slow(held):
        seen = observe(held)
        clock[0] += 8
        return seen
    monkeypatch.setattr(agent, 'observe_link', slow)
    begin_calls = len(fake.calls)
    with pytest.raises(agent.WifiFailure, match='did not rejoin the same network within 5 seconds'):
        agent.wait_link({'session': session, 'timeout': 5}, 'up')
    assert not [call for call in fake.calls[begin_calls:] if call[0] == 'ping']
    # The same observation inside the window passes.
    clock[0] = 0.0
    monkeypatch.setattr(agent, 'observe_link', observe)
    assert agent.wait_link({'session': session, 'timeout': 5}, 'up')['link'] == 'up'

    # Link-down: the carrier is first read as down after the window.
    clock[0] = 0.0

    def late(interface):
        clock[0] += 6
        return '0'
    monkeypatch.setattr(agent, 'carrier', late)
    with pytest.raises(agent.WifiFailure, match='stayed up for 5 seconds'):
        agent.wait_link({'session': session, 'timeout': 5}, 'down')


def test_agent_hold_keeps_session_and_release_restores(monkeypatch, tmp_path):
    fake, session, root = held_session(monkeypatch, tmp_path)
    profile = fake.active
    unit = 'fone-wifi-cleanup-' + session
    assert (root / 'state.json').is_file() and (root / 'session.json').is_file()
    saved = (root / 'session.json').read_text()
    assert 'private-wifi-value' not in saved
    assert json.loads(saved)['routes'] == ROUTES and json.loads(saved)['profile'] == profile
    assert ('nmcli', 'connection', 'modify', '--temporary', 'uuid', profile, 'connection.autoconnect', 'yes',
            'connection.autoconnect-retries', '0') in fake.calls
    assert ('nmcli', 'connection', 'delete', 'uuid', profile) not in fake.calls
    assert ('systemctl', 'stop', unit + '.timer') not in fake.calls
    assert any(call[0] == 'systemd-run' and '--unit=' + unit in call for call in fake.calls)
    # The profile keeps autoconnect=false on disk; only the in-memory copy may rejoin.
    assert 'autoconnect=false' in fake.profiles[profile]

    result = agent.release({'session': session})
    assert result == {'session': 'released',
                      'restoration': {'connection_uuid': 'user-uuid', 'radio': 'enabled', 'autoconnect': 'yes',
                                      'temporary_profiles_removed': 1}}
    assert ('nmcli', 'connection', 'delete', 'uuid', profile) in fake.calls
    assert fake.calls[-1] == ('systemctl', 'stop', unit + '.timer')
    assert not root.exists()
    assert agent.release({'session': session}) == {'session': 'absent'}

    # A failing held run cleans up exactly as an ordinary one.
    failing = FakeNetworkManager()
    failing.refuse_autoconnect = True
    other = uuid.uuid4().hex
    with pytest.raises(agent.WifiFailure, match='enabling autoconnect'):
        drive_agent(monkeypatch, failing, agent.run, scenario_request(hold=True, session=other))
    assert not (tmp_path / ('run/fone-wifi-' + other)).exists()
    assert ('systemctl', 'stop', 'fone-wifi-cleanup-' + other + '.timer') in failing.calls
    assert any(call[1:3] == ('connection', 'delete') for call in failing.calls)


def test_agent_release_failure_keeps_the_timer_armed(monkeypatch, tmp_path):
    fake, session, root = held_session(monkeypatch, tmp_path)
    original = fake.nm

    def nm(*args, **kwargs):
        if args[:2] == ('connection', 'delete'):
            raise RuntimeError('deletion failed')
        return original(*args, **kwargs)
    monkeypatch.setattr(agent, 'nm', nm)
    with pytest.raises(RuntimeError, match='profile removal failed'):
        agent.release({'session': session})
    assert (root / 'state.json').is_file()
    assert not [call for call in fake.calls if call[0] == 'systemctl']


@pytest.mark.parametrize('session', ['../../etc', 'A' * 32, 'a' * 31, 'a' * 33, None, 7, 'a' * 31 + '\n'])
def test_agent_refuses_a_session_that_is_not_32_hex_characters(monkeypatch, tmp_path, session):
    remap_run(monkeypatch, tmp_path)
    fake = FakeNetworkManager()
    with pytest.raises(RuntimeError, match='Invalid Wi-Fi session token'):
        drive_agent(monkeypatch, fake, agent.run, scenario_request(hold=True, session=session))
    for function in (lambda: agent.wait_link({'session': session, 'timeout': 5}, 'down'),
                     lambda: agent.release({'session': session})):
        with pytest.raises(RuntimeError, match='Invalid Wi-Fi session token'):
            function()
    assert sorted(path.name for path in (tmp_path / 'run').iterdir()) == ['NetworkManager']
    assert not [call for call in fake.calls if call[0] == 'systemd-run']


@pytest.mark.parametrize('timeout', [0, 121, '5', 5.0, True, None])
def test_agent_wait_timeout_is_bounded(monkeypatch, tmp_path, timeout):
    fake, session, _ = held_session(monkeypatch, tmp_path)
    with pytest.raises(RuntimeError, match='Invalid Wi-Fi wait timeout'):
        agent.wait_link({'session': session, 'timeout': timeout}, 'down')


def test_router_scripts_clean_the_exchange_rule_on_release_and_expiry():
    routeros = Path(agent.__file__).parents[1] / 'infrastructure/equipment/mikrotik/routeros'
    control = (routeros / 'control.rsc').read_text()
    watchdog = (routeros / 'watchdog.rsc').read_text()
    allowlist = next(line for line in control.splitlines() if 'do={:error "unknown operation"}' in line)
    assert '$op="ap-exchange"' in allowlist
    acquire = next(line for line in control.splitlines() if 'gateway="172.31.250.1"' in line)
    assert '"ap_exchange"=true' in acquire and 'fetch=[/system device-mode get fetch]' in acquire
    tag = ':local apxTag ("fo-system-testing/ap-exchange/" . $token)'
    removal = '/ip firewall filter remove [find where comment=$apxTag]'
    assert tag in control and tag in watchdog
    # Release: inside the release-only block, before the lease state is cleared.
    release = control[control.index(':if ($op="release") do={\n                    :set stage "ap-exchange-cleanup"'):]
    release = release[:release.index('/tool netwatch set $timer comment="{\\"token\\":\\"\\"}"')]
    assert removal in release
    assert watchdog.index(removal) < watchdog.index('/tool netwatch set $timer comment=')
    # The only accept the operation adds: replies on the test bridge, tagged for its lease.
    rules = [line.strip() for line in control.splitlines() if 'comment=$apxTag' in line and ' add ' in line]
    assert rules == ['/ip firewall filter add chain=input action=accept in-interface=fo-wifi-test '
                     'connection-state=established,related comment=$apxTag '
                     'place-before=[:pick [/ip firewall filter find where dynamic=no] 0]']
    # The station fetch nightly exercises (control.rsc line 190 at 89442db) is unchanged.
    station_fetch = (':local response [/tool fetch address=("@" . $vrfName) url=$url src-address=$src '
                     'http-method=post http-data=[:pick $up 0 16384] '
                     'http-header-field="Content-Type:application/octet-stream" http-max-redirect-count=0 '
                     'idle-timeout=2s output=user as-value]')
    assert '                        ' + station_fetch + '\n' in control
