"""Wi-Fi station transfer across an access point interruption, with fake devices only.

Nothing here reaches a DUT or a router: the agent runs against recorded NetworkManager
and command calls, the controller against FakeRouter and FakeStationDut.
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

import pytest

from fone_testing.platforms.linux.remote import network_link
from fone_testing.platforms.linux.remote import wifi as agent
from fone_testing.platforms.linux import wifi as wifi_client
from fone_testing.platforms.linux.wifi import PAYLOAD_BYTES, reference_digests
from fone_testing.infrastructure.equipment.mikrotik.wifi import WifiRouter
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext as Suite
from fone_testing.runtime.errors import ConnectionLost, Failure
from tests.framework.fakes.wifi import FakeStationDut
from tests.framework.fakes.wifi_rest import FakeRouter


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
        if args == ('-t', '--escape', 'no', '-f', 'IN-USE,BSSID,CHAN,SSID-HEX,SECURITY', 'device', 'wifi', 'list',
                    'ifname', 'wlan0', '--rescan', 'no'):
            return f'*:{self.bssid}:{self.channel}:464f4e452d74657374:WPA2'
        if args == ('-g', 'UUID', 'connection', 'show'):
            return '\n'.join(['user-uuid', *self.profiles])
        if args[:3] == ('connection', 'modify', '--temporary'):
            self.autoconnect[args[4]] = args[6]
            return ''
        if args[:2] == ('-g', 'connection.autoconnect'):
            return 'no' if self.refuse_autoconnect else self.autoconnect.get(args[-1], 'no')
        return ''

    def command(self, argv, timeout=15, *, check=True, returncode=False):
        self.calls.append(tuple(argv))
        if returncode:
            return 1 if self.ping_fails else 0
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
        with monkeypatch.context() as scoped:
            scoped.setattr(agent.uuid, 'uuid4', mock.Mock(side_effect=list(uuids)))
            return function(*args)
    return function(*args)


def test_wifi_observations_keep_owned_cleanup_and_credentials_off_the_command_line(monkeypatch, tmp_path):
    real = remap_run(monkeypatch, tmp_path)
    fake = FakeNetworkManager()
    token, profile = uuid.UUID(int=1), uuid.UUID(int=2)
    result = drive_agent(monkeypatch, fake, agent.run, scenario_request(), uuids=(token, profile))
    root = tmp_path / ('run/fone-wifi-' + token.hex)
    unit = 'fone-wifi-cleanup-' + token.hex
    assert result['status'] == 'passed'
    assert result['connections'][0]['bssid'] == BSSID.lower()
    assert result['connections'][0]['ssid'] == 'FONE-test'
    assert result['restoration'] == {'connection_uuid': 'user-uuid', 'radio': 'enabled', 'autoconnect': 'yes',
                                     'temporary_profiles_removed': 1}
    assert ('nmcli', 'connection', 'delete', 'uuid', str(profile)) in fake.calls
    assert fake.calls[-1] == ('systemctl', 'stop', unit + '.timer')
    assert 'autoconnect=false' in fake.profiles[str(profile)]
    assert 'private-wifi-value' not in json.dumps(fake.calls)
    assert not root.exists() and real(agent.__file__).is_file()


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
    suite.resources.reporting = Reporting(Sanitizer(), enabled=False)
    return suite


@contextmanager
def station_transfer(tmp_path, fake=None, log=None, **knobs):
    """A real WifiClient and REST transport over a fake router and DUT."""
    suite = controller(tmp_path)
    log = [] if log is None else log
    fake = fake or FakeRouter()
    dut = FakeStationDut(fake, log=log, **knobs)
    suite.resources.shell = dut
    with fake.connect('https://router.test', username='test', password='test') as rest:
        router = WifiRouter(rest, suite.resources.reporting.register_secret)
        original = router.require_fetch

        def require():
            log.append('prerequisite')
            original()
        router.require_fetch = require
        with rest.create_access_point(name='fo-wifi-transfer', radio='wifi2', bridge='fo-wifi-test',
                                      ssid='FONE-transfer', passphrase=PASSPHRASE) as access_point:
            ap = wifi_client.WifiNetwork('FONE-transfer', 'wpa2', '2ghz', access_point.bssid,
                                         GATEWAY, SUBNET, PASSPHRASE)
            yield SimpleNamespace(suite=suite, fake=fake, dut=dut, router=router, ap=ap,
                                  ap_id=access_point.id, log=log)


def agent_calls(dut, mode=None):
    return [call for call in dut.calls if call['kind'] == 'run' and len(call['argv']) > 3
            and call['argv'][3].endswith('/wifi_client.py') and call['argv'][4:5] == ([mode] if mode else [])]


def test_held_session_uses_fresh_exchange_data_and_releases_owned_resources(tmp_path):
    with station_transfer(tmp_path) as bench:
        bench.router.require_fetch()
        with bench.suite.dut.linux.wifi.hold(bench.ap, payload=True) as session:
            first = session.exchange(bench.router)
            second = session.exchange(bench.router)
            assert first['nonce'] != second['nonce']
            for result in (first, second):
                assert result['address'] == session.initial.address
                assert result['server']['nonce'] == result['nonce']
                assert result['server']['upload_bytes'] == result['server']['download_bytes'] == PAYLOAD_BYTES
                assert (result['server']['upload_sha256'], result['server']['download_sha256']) == reference_digests(result['nonce'])
        with pytest.raises(Failure, match='session is closed'):
            session.wait_down()
        assert len(agent_calls(bench.dut, '--release')) == 1
        begins = agent_calls(bench.dut)
        assert len(begins) == 1
        for call in bench.dut.calls:
            assert PASSPHRASE not in json.dumps(call['argv'])
            if call is not begins[0] and call['stdin'] is not None:
                assert PASSPHRASE.encode() not in call['stdin']
        assert PASSPHRASE.encode() in begins[0]['stdin']
        assert sorted(bench.dut.files) == [bench.suite.resources.remote + '/wifi_client.py']
    assert not bench.fake.records


def failed_session(tmp_path, match, *, fail_body=False, **knobs):
    with pytest.raises((Failure, AssertionError), match=match) as raised:
        with station_transfer(tmp_path, **knobs) as bench:
            with bench.suite.dut.linux.wifi.hold(bench.ap, payload=True):
                if fail_body:
                    raise AssertionError('product assertion failed')
    assert not bench.fake.records
    return bench, raised.value


@pytest.mark.parametrize('fail_begin', [False, True])
def test_failed_operation_releases_the_held_session(tmp_path, fail_begin):
    bench, error = failed_session(tmp_path, '.', fail_body=True, fail_begin=fail_begin)
    releases = agent_calls(bench.dut, '--release')
    assert len(releases) == 1
    reply = json.loads(bench.suite.resources.output.joinpath(releases[0]['label'] + '.json').read_text())
    assert reply['session'] == ('absent' if fail_begin else 'released')
    assert 'restoration' not in str(error)


def test_absent_session_after_a_held_begin_is_a_restoration_failure(tmp_path):
    with pytest.raises(Failure, match='restoration') as raised:
        with station_transfer(tmp_path) as bench:
            with bench.suite.dut.linux.wifi.hold(bench.ap):
                bench.dut.sessions.clear()
    assert raised.value.__cause__ is None
    assert not bench.fake.records


def test_cleanup_failure_is_reported_with_the_product_assertion(tmp_path):
    bench, error = failed_session(tmp_path, 'product assertion failed.*restoration', fail_body=True, fail_release=True)
    assert 'restoration failed' in str(error)
    assert isinstance(error.__cause__, AssertionError)
    assert len(agent_calls(bench.dut, '--release')) == 1
    bench, error = failed_session(tmp_path / 'passed', 'restoration', fail_release=True)
    assert error.__cause__ is None


def test_router_without_fetch_fails_before_touching_the_dut(tmp_path):
    with pytest.raises(Failure, match='Fetch enabled in RouterOS Device Mode'):
        with station_transfer(tmp_path, fake=FakeRouter(fetch=False)) as bench:
            bench.router.require_fetch()
    assert bench.dut.calls == [] and not bench.fake.records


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


@pytest.mark.parametrize('operation,stage', [('wait_down', 'wait-down'), ('wait_up', 'wait-up'), ('exchange', 'exchange')])
def test_session_budget_expiry_fails_and_still_releases(tmp_path, monkeypatch, operation, stage):
    clock = Clock('begin hold', wifi_client.SCENARIO_SECONDS - 5)
    monkeypatch.setattr(wifi_client, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda _: None))
    with pytest.raises(Failure, match=f'budget of 240 s exhausted before {stage}'):
        with station_transfer(tmp_path, log=clock) as bench:
            with bench.suite.dut.linux.wifi.hold(bench.ap, payload=True) as session:
                if operation == 'exchange':
                    session.exchange(bench.router)
                else:
                    getattr(session, operation)()
    assert [event for event in clock if event != 'upload'] == ['begin hold', 'release']
    assert agent_calls(bench.dut, '--release')[0]['timeout'] == 120
    assert not bench.fake.records


@pytest.mark.parametrize('occurrence', [1, 2])
def test_exchange_that_ends_after_the_budget_fails_and_still_releases(tmp_path, monkeypatch, occurrence):
    clock = Clock('exchange', wifi_client.SCENARIO_SECONDS + 5, occurrence)
    monkeypatch.setattr(wifi_client, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda _: None))
    with pytest.raises(Failure, match='budget of 240 s exhausted during the exchange'):
        with station_transfer(tmp_path, log=clock) as bench:
            with bench.suite.dut.linux.wifi.hold(bench.ap, payload=True) as session:
                for _ in range(occurrence):
                    session.exchange(bench.router)
    assert clock.count('exchange') == occurrence
    assert clock[-1] == 'release' and len(agent_calls(bench.dut, '--release')) == 1
    assert not bench.fake.records


def test_files_left_on_the_dut_are_a_cleanup_failure(tmp_path):
    bench, error = failed_session(tmp_path, 'payload helper files were not removed.*exit 1', fail_remove=True)
    assert error.__cause__ is None
    assert len(agent_calls(bench.dut, '--release')) == 1
    assert any('/wifi-link-' in path for path in bench.dut.files)
    _, error = failed_session(tmp_path / 'failed', 'product assertion failed.*payload helper files were not removed',
                              fail_body=True, fail_remove=True)
    assert isinstance(error.__cause__, AssertionError)


def lost_connection(tmp_path, match, *points):
    with pytest.raises(ConnectionLost, match=match) as raised:
        with station_transfer(tmp_path, connection_lost=points) as bench:
            with bench.suite.dut.linux.wifi.hold(bench.ap, payload=True) as session:
                session.wait_down()
    assert not bench.fake.records
    return bench, raised.value


def test_connection_lost_in_operation_and_cleanup_stays_connection_lost(tmp_path):
    bench, error = lost_connection(tmp_path, 'exit 255.*restoration.*payload helper files were not removed',
                                   '--wait-down', '--release', 'rm')
    assert isinstance(error.__cause__, ConnectionLost)
    assert len(agent_calls(bench.dut, '--release')) == 1


def test_connection_lost_with_clean_restoration_stays_connection_lost(tmp_path):
    bench, error = lost_connection(tmp_path, 'exit 255', '--wait-down')
    assert 'restoration' not in str(error)
    assert bench.log[-1] == 'release'


@pytest.mark.parametrize('point,match', [('--release', 'restoration.*exit 255'),
                                         ('rm', 'payload helper files were not removed.*exit 255')])
def test_connection_lost_only_during_cleanup_is_connection_lost(tmp_path, point, match):
    _, error = lost_connection(tmp_path, match, point)
    assert error.__cause__ is None


def test_connection_lost_during_cleanup_wins_over_a_product_assertion(tmp_path):
    _, error = failed_session(tmp_path, 'product assertion failed.*restoration.*exit 255', fail_body=True,
                              connection_lost={'--release'})
    assert isinstance(error, ConnectionLost) and isinstance(error.__cause__, AssertionError)


def test_failures_without_a_lost_connection_do_not_claim_one(tmp_path):
    for index, knobs in enumerate(({'fail_body': True, 'fail_release': True}, {'fail_release': True},
                                   {'fail_remove': True}, {'fail_body': True})):
        _, error = failed_session(tmp_path / str(index), '.', **knobs)
        assert type(error) in (Failure, AssertionError), knobs


def test_stage_timeouts_are_capped_by_the_time_left(tmp_path, monkeypatch):
    clock = Clock('begin hold', 200)
    monkeypatch.setattr(wifi_client, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda _: None))
    with station_transfer(tmp_path, log=clock) as bench:
        with bench.suite.dut.linux.wifi.hold(bench.ap) as session:
            session.wait_down()
            session.wait_up()
    begin, down, up = (agent_calls(bench.dut, mode)[0] for mode in (None, '--wait-down', '--wait-up'))
    assert begin['timeout'] == 150
    assert json.loads(down['stdin'])['timeout'] == 30
    assert json.loads(up['stdin'])['timeout'] == 40


def held_session(monkeypatch, tmp_path, fake=None, clock=None):
    """A real held run of the agent; returns the fake NetworkManager, the session token and its root."""
    remap_run(monkeypatch, tmp_path)
    fake = fake or FakeNetworkManager()
    session = uuid.uuid4().hex
    result = drive_agent(monkeypatch, fake, agent.run, scenario_request(hold=True, session=session))
    assert result['status'] == 'held' and result['session'] == session
    if clock is not None:
        fake.clock = clock

        def sleep(seconds):
            clock[0] += seconds
        monkeypatch.setattr(agent, 'time', SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    return fake, session, tmp_path / ('run/fone-wifi-' + session)


def test_agent_wait_down_returns_the_last_carrier_and_timeout(monkeypatch, tmp_path):
    clock = [0.0]
    fake, session, _ = held_session(monkeypatch, tmp_path, clock=clock)
    monkeypatch.setattr(agent, 'carrier', lambda interface: '1')
    result = agent.wait_link({'session': session, 'timeout': 1}, 'down')
    assert result['carrier'] == '1' and result['link'] == 'up' and result['timed_out']
    clock[0] = 0.0
    values = iter(['1', '1', '0'])
    monkeypatch.setattr(agent, 'carrier', lambda interface: next(values))
    result = agent.wait_link({'session': session, 'timeout': 5}, 'down')
    assert result['carrier'] == '0' and result['link'] == 'down' and not result['timed_out']
    assert result['seconds'] == pytest.approx(0.4)


def test_agent_recovery_returns_unexpected_facts_without_activation_or_scan(monkeypatch, tmp_path):
    clock = [0.0]
    fake, session, _ = held_session(monkeypatch, tmp_path, clock=clock)
    monkeypatch.setattr(agent, 'carrier', lambda interface: '1')
    fake.bssid, fake.channel, fake.address = '02:00:00:00:00:99', 36, '192.168.1.5'
    fake.active = 'other-uuid'
    fake.routes = [{'dst': 'default', 'gateway': GATEWAY, 'dev': 'wlan0'}]
    fake.ping_fails = True
    start = len(fake.calls)
    result = agent.wait_link({'session': session, 'timeout': 25}, 'up')
    assert result['active_connection'] == 'other-uuid' and not result['timed_out']
    value = result['connection']
    assert value['bssid'] == fake.bssid and value['channel'] == 36
    assert value['address'] == fake.address and value['band'] == '5ghz'
    assert value['gateway_ping_exit_code'] == 1
    assert value['routes_after'] == fake.routes and value['routes_before'] != value['routes_after']
    waited = fake.calls[start:]
    assert not [call for call in waited if call[1:3] == ('connection', 'up')]
    assert not [call for call in waited if call[1:4] == ('device', 'wifi', 'rescan')]


def test_agent_marks_an_observation_completed_after_its_window(monkeypatch, tmp_path):
    clock = [0.0]
    fake, session, _ = held_session(monkeypatch, tmp_path, clock=clock)
    monkeypatch.setattr(agent, 'carrier', lambda interface: '1')
    observe = agent.observe_link
    def slow(held):
        value = observe(held)
        clock[0] += 8
        return value
    monkeypatch.setattr(agent, 'observe_link', slow)
    assert agent.wait_link({'session': session, 'timeout': 5}, 'up')['timed_out']
    clock[0] = 0.0
    monkeypatch.setattr(agent, 'observe_link', observe)
    assert not agent.wait_link({'session': session, 'timeout': 5}, 'up')['timed_out']
    def late(interface):
        clock[0] += 6
        return '0'
    monkeypatch.setattr(agent, 'carrier', late)
    assert agent.wait_link({'session': session, 'timeout': 5}, 'down')['timed_out']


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
    assert result == {'status': 'passed', 'session': 'released',
                      'restoration': {'connection_uuid': 'user-uuid', 'radio': 'enabled', 'autoconnect': 'yes',
                                      'temporary_profiles_removed': 1}}
    assert ('nmcli', 'connection', 'delete', 'uuid', profile) in fake.calls
    assert fake.calls[-1] == ('systemctl', 'stop', unit + '.timer')
    assert not root.exists()
    assert agent.release({'session': session}) == {'status': 'passed', 'session': 'absent'}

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


def test_router_rest_removes_each_temporary_exchange_rule(tmp_path):
    with station_transfer(tmp_path) as bench:
        with bench.suite.dut.linux.wifi.hold(bench.ap, payload=True) as session:
            session.exchange(bench.router)
            session.exchange(bench.router)
        assert set(bench.fake.tables['/ip/firewall/filter']) == {'*default'}
        rules = [fields for method, path, _, fields in bench.fake.calls
                 if method == 'PUT' and path == '/ip/firewall/filter']
        assert len(rules) == 2
        for rule in rules:
            assert rule['in-interface'] == 'fo-wifi-test'
            assert rule['connection-state'] == 'established,related'
            assert rule['protocol'] == 'tcp'
            assert rule['dst-address'] == GATEWAY
            assert rule['place-before'] == '*default'
