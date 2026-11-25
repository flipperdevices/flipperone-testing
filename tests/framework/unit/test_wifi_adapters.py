import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
import tempfile
from unittest import mock

from tests.framework.fakes.wifi import FakeBroker
from fone_testing.infrastructure.equipment.mikrotik import MikroTik, RouterError, SSHTransport
from fone_testing.infrastructure.equipment.mikrotik.client import ros_string
from fone_testing.infrastructure.equipment.mikrotik.provision import render, render_upgrade, ssh_command
from tests.framework.fakes.scenario_loader import load

dut_client = load('wifi')


class WifiControllerTests(unittest.TestCase):
    def test_station_requires_the_expected_bssid_and_dhcp_server(self):
        for bssid, server, error in (
            ('02:00:00:00:00:AA', '192.168.88.1', None),
            ('02:00:00:00:00:02', '192.168.88.1', 'another BSSID'),
            ('02:00:00:00:00:AA', '192.168.88.2', 'another server'),
        ):
            with self.subTest(error=error):
                broker = FakeBroker()
                station = {'bssid': bssid, 'dhcp_server': server, 'address': '192.168.88.10/24'}

                def transport(request):
                    response = broker(request)
                    if request['operation'] == 'acquire':
                        response['result']['station'] = True
                    if request['operation'] == 'station-status':
                        response['result'] = station
                    return response

                with MikroTik(transport) as router:
                    args = dict(band='2ghz', bssid='02:00:00:00:00:aa',
                                dhcp_server='192.168.88.1', security='open')
                    if error:
                        with self.assertRaisesRegex(RouterError, error):
                            router.connect_station('DUT AP', **args)
                    else:
                        self.assertEqual(router.connect_station('DUT AP', **args)['bssid'], args['bssid'])
                self.assertIsNone(broker.owner)

    def test_arbitrary_ssids_and_updates_are_owned_and_cleaned_after_failure(self):
        broker, secrets = FakeBroker(), []
        with self.assertRaisesRegex(AssertionError, 'test failed'):
            with MikroTik(broker, register_secret=secrets.append) as router:
                ap = router.create('"$;\\\nТест', passphrase='first password')
                router.update(ap, ssid='new', hidden=True, enabled=False, passphrase='second password')
                self.assertNotIn('second password', repr(ap))
                self.assertEqual(router.status()['aps'], [ap.name])
                raise AssertionError('test failed')
        self.assertEqual(secrets, ['first password', 'second password'])
        self.assertIsNone(broker.owner)
        self.assertEqual(broker.aps, {})
        self.assertEqual([q['operation'] for q in broker.calls],
                         ['acquire', 'create', 'update', 'status', 'release'])

    def test_lost_acquire_or_create_response_does_not_leak_resources(self):
        for operation in ('acquire', 'create'):
            with self.subTest(operation=operation):
                broker = FakeBroker()
                broker.lose_response = operation
                with self.assertRaises(RouterError):
                    with MikroTik(broker) as router:
                        router.create('test', security='open')
                self.assertIsNone(broker.owner)
                self.assertFalse(broker.aps)

    def test_second_fixture_cannot_steal_or_release_live_lease(self):
        broker = FakeBroker()
        with MikroTik(broker) as first:
            ap = first.create('owned', security='open')
            with self.assertRaises(RouterError):
                with MikroTik(broker):
                    self.fail('A second lease was accepted')
            self.assertEqual(broker.owner, first.token)
            self.assertIn(ap.name, broker.aps)

    def test_rejects_foreign_aps_and_router_properties_before_transport(self):
        broker = FakeBroker()
        with MikroTik(broker) as router:
            ap = router.create('owned', security='open')
            before = len(broker.calls)
            for changes in ({'master_interface': 'ether1'}, {'ssid': 'я' * 17}, {'hidden': 'yes'}):
                with self.assertRaises(ValueError):
                    router.update(ap, **changes)
            with self.assertRaises(ValueError):
                router.remove(replace(ap))
            self.assertEqual(len(broker.calls), before)

    def test_cleanup_failure_is_visible_and_can_be_retried_after_deadline(self):
        broker = FakeBroker()
        router = MikroTik(broker).__enter__()
        broker.fail_release = True
        with self.assertRaisesRegex(RouterError, 'cleanup failure'):
            router.close()
        self.assertTrue(router.acquired)
        broker.fail_release = False
        router.close()
        self.assertFalse(router.acquired)

    def test_release_refused_during_the_watchdog_job_is_retried(self):
        broker = FakeBroker()
        router = MikroTik(broker).__enter__()
        refusals = iter([True, True, False])
        answer = broker.__call__

        def busy(request):
            if request['operation'] == 'release' and next(refusals):
                return {'request': request['request'], 'ok': False,
                        'error': 'operation refused or failed at request-validation'}
            return answer(request)
        router.transport = busy
        with mock.patch('fone_testing.infrastructure.equipment.mikrotik.client.time.sleep') as sleep:
            router.close()
        self.assertFalse(router.acquired)
        self.assertEqual(sleep.call_count, 2)

    def test_every_byte_is_escaped_before_routeros_parsing(self):
        value = '"$;\\\nТест'
        encoded = ros_string(value)
        self.assertNotIn('$', encoded)
        self.assertNotIn(';', encoded)
        self.assertNotIn('\n', encoded)
        decoded = bytes(int(v, 16) for v in encoded[1:-1].split('\\')[1:]).decode()
        self.assertEqual(decoded, value)

    def test_ssh_requires_pinned_host_and_matching_envelope_not_exit_zero(self):
        transport = SSHTransport('192.0.2.1', 'ci', '/tmp/key', '/tmp/known_hosts')
        q = {'request': 'abc', 'passphrase': 'never reveal me'}
        for output in (b'script error: bad argument', b'FO_WIFI {"request":"foreign","ok":true}'):
            with mock.patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=output)) as run:
                with self.assertRaises(RouterError) as error:
                    transport(q)
                self.assertNotIn('never reveal me', str(error.exception))
                argv = run.call_args.args[0]
                self.assertIn('StrictHostKeyChecking=yes', argv)
                self.assertNotIn('never reveal me', argv[-1])
        output = b'FO_WIFI {"request":"abc","ok":true,"result":{}}'
        with mock.patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=output)):
            self.assertTrue(transport(q)['ok'])

    def test_missing_infrastructure_fails_instead_of_skipping_mandatory_check(self):
        with mock.patch.dict('os.environ', {}, clear=True), self.assertRaises(RouterError):
            SSHTransport.from_environment()

    def test_provision_is_render_only_and_limits_sources_to_individual_hosts(self):
        key = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakePublicKey test'
        with self.assertRaises(ValueError):
            render(key, ['0.0.0.0/0'])
        setup = render(key, ['10.46.30.241/32'])
        self.assertIn('policy=ssh,read', setup)
        self.assertIn('address=10.46.30.241/32', setup)
        self.assertNotIn('/system reset', setup)
        self.assertNotIn('/interface wifi set wifi', setup)
        command = ssh_command(setup)
        self.assertNotIn('\n', command)
        self.assertLess(len(command.encode()), 65536)
        self.assertIn('/tool netwatch add name=fo-wifi-watchdog host=127.0.0.1', command)
        self.assertNotIn('/system device-mode update', command)
        upgrade = ssh_command(render_upgrade())
        self.assertIn('Wi-Fi broker is busy', upgrade)
        self.assertIn('source=$oldControl', upgrade)
        self.assertNotIn('/user add', upgrade)

    def test_dut_profile_escapes_ssid_and_preserves_control_route(self):
        ap = {'ssid': 'a\n[wifi-security]', 'passphrase': 'a b\\c"d ef', 'security': 'wpa3',
              'band': '5ghz', 'hidden': True, 'bssid': '02:00:00:00:00:01'}
        text = dut_client.profile_text(ap, 'wlan0', 'uuid')
        self.assertEqual(text.count('[wifi-security]'), 1)
        self.assertIn('never-default=true', text)
        self.assertIn('ignore-auto-dns=true', text)
        self.assertIn('method=disabled', text)
        self.assertIn('psk=a\\sb\\\\c"d\\sef', text)
        self.assertIn('key-mgmt=sae', text)
        self.assertIn('pmf=3', text)

    def test_dut_cleanup_removes_only_owned_uuids_and_restores_previous_connection(self):
        for failed in (False, True):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as directory:
                state = Path(directory) / 'state.json'
                state.write_text(json.dumps({'profiles': ['test-uuid'], 'previous': 'user-uuid',
                                             'interface': 'wlan0', 'radio': 'disabled', 'autoconnect': 'no'}))
                def nm(*args, **kwargs):
                    if args == ('-g', 'UUID', 'connection', 'show'):
                        return 'test-uuid\nuser-uuid\nunrelated-uuid'
                    if args == ('connection', 'delete', 'uuid', 'test-uuid') and failed:
                        raise RuntimeError('deletion failed')
                    if args == ('-g', 'GENERAL.AUTOCONNECT', 'device', 'show', 'wlan0'):
                        return 'no'
                    return ''
                with mock.patch.object(dut_client, 'nm', side_effect=nm) as called:
                    if failed:
                        with self.assertRaisesRegex(RuntimeError, 'profile removal failed'):
                            dut_client.cleanup(state)
                        self.assertTrue(state.exists(), 'watchdog must retain state for its retry')
                    else:
                        dut_client.cleanup(state)
                        self.assertFalse(state.exists())
                    called.assert_any_call('connection', 'up', 'uuid', 'user-uuid', 'ifname', 'wlan0', timeout=95)
                    called.assert_any_call('radio', 'wifi', 'off')
                    called.assert_any_call('device', 'set', 'wlan0', 'autoconnect', 'no')
                    deletions = [call.args[-1] for call in called.call_args_list if call.args[:2] == ('connection', 'delete')]
                    self.assertEqual(deletions, ['test-uuid'])

    def test_cleanup_waits_for_usb_wifi_to_reappear_and_disconnect(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / 'state.json'
            state.write_text(json.dumps({'profiles': [], 'previous': '',
                                         'interface': 'wlan0', 'radio': 'enabled'}))
            replies = iter([RuntimeError('device absent'), 'old-uuid', ''])
            def nm(*args, **kwargs):
                if args[:2] == ('-g', 'GENERAL.CON-UUID'):
                    value = next(replies)
                    if isinstance(value, Exception):
                        raise value
                    return value
                return ''
            with mock.patch.object(dut_client, 'nm', side_effect=nm), mock.patch.object(dut_client.time, 'sleep'):
                dut_client.cleanup(state)
            self.assertFalse(state.exists())

    def test_nmcli_error_classification_never_echoes_credentials(self):
        output = SimpleNamespace(returncode=4, stdout='',
                                 stderr='The Wi-Fi network could not be found; psk=private value')
        with mock.patch('subprocess.run', return_value=output):
            with self.assertRaisesRegex(RuntimeError, 'network-not-found') as error:
                dut_client.nm('connection', 'up', 'uuid', 'test-uuid')
        self.assertNotIn('private value', str(error.exception))

    def test_directed_hidden_ssid_scan_waits_for_an_existing_scan(self):
        ap = {'ssid': 'new hidden SSID', 'bssid': '02:00:00:00:00:01', 'band': '5ghz'}
        row = ap['ssid'].encode().hex() + ':' + ap['bssid'] + ':36'
        with mock.patch.object(dut_client, 'nm', side_effect=[RuntimeError('nmcli failed (scan-busy)'), '', row]) as called, \
                mock.patch.object(dut_client.time, 'sleep'):
            result = dut_client.directed_scan('wlan0', ap)
        self.assertEqual(result['status'], 'visible')
        self.assertEqual(called.call_count, 3)
        self.assertEqual(called.call_args_list[:2], [mock.call(
            'device', 'wifi', 'rescan', 'ifname', 'wlan0', 'ssid', ap['ssid'], timeout=15)] * 2)

    def test_directed_scan_waits_for_exact_ssid_bssid_and_band(self):
        ap = {'ssid': 'new:SSID\\\nТест', 'bssid': '02:00:00:00:00:01', 'band': '5ghz'}
        ssid = ap['ssid'].encode().hex().upper()
        matching = ssid + ':' + ap['bssid'] + ':36'
        rows = ['', '6f6c64:' + ap['bssid'] + ':36',
                ssid + ':02:00:00:00:00:02:36',
                ssid + ':' + ap['bssid'] + ':1', matching]
        with mock.patch.object(dut_client, 'nm', side_effect=['', *rows]) as called, \
                mock.patch.object(dut_client.time, 'sleep'):
            result = dut_client.directed_scan('wlan0', ap)
        self.assertEqual(result['status'], 'visible')
        self.assertEqual(result['polls'], len(rows))
        self.assertEqual(called.call_count, 1 + len(rows))
        called.assert_called_with('-t', '--escape', 'no', '-f', 'SSID-HEX,BSSID,CHAN',
                                  'device', 'wifi', 'list', 'ifname', 'wlan0', '--rescan', 'no')

    def test_absent_ap_times_out_with_safe_scan_evidence(self):
        ap = {'ssid': 'expected', 'bssid': '02:00:00:00:00:01', 'band': '2ghz',
              'passphrase': 'never report this password'}
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds
        with mock.patch.object(dut_client, 'nm', return_value='private-neighbor:02:00:00:00:00:02:1'), \
                mock.patch.object(dut_client.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(dut_client.time, 'sleep', side_effect=sleep):
            with self.assertRaises(dut_client.WifiFailure) as failure:
                dut_client.directed_scan('wlan0', ap)
        self.assertLessEqual(clock[0], 20)
        self.assertEqual(failure.exception.diagnostics['scan']['status'], 'not-visible')
        self.assertEqual(failure.exception.diagnostics['scan']['requests'], 2)
        evidence = str(failure.exception) + json.dumps(failure.exception.diagnostics)
        self.assertNotIn('never report this password', evidence)
        self.assertNotIn('private-neighbor', evidence)

    def test_late_hidden_ap_requires_a_fresh_scan_within_original_deadline(self):
        ap = {'ssid': 'renamed hidden SSID', 'bssid': '02:00:00:00:00:01', 'band': '2ghz'}
        clock = [0.0]
        requests = []

        def nm(*args, **kwargs):
            if args[:3] == ('device', 'wifi', 'rescan'):
                requests.append(clock[0])
                return ''
            # The AP started after scan 1: polling its cache cannot discover it.
            if len(requests) < 2:
                return '6f6c64:' + ap['bssid'] + ':13'
            return ap['ssid'].encode().hex() + ':' + ap['bssid'] + ':13'

        def sleep(seconds):
            clock[0] += seconds

        with mock.patch.object(dut_client, 'nm', side_effect=nm), \
                mock.patch.object(dut_client.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(dut_client.time, 'sleep', side_effect=sleep):
            result = dut_client.directed_scan('wlan0', ap)
        self.assertEqual(result['status'], 'visible')
        self.assertEqual(requests, [0, 10])
        self.assertEqual(result['requests'], 2)
        self.assertLess(clock[0], 20)

    def test_directed_scan_does_not_retry_unrelated_errors(self):
        ap = {'ssid': 'expected', 'bssid': '02:00:00:00:00:01', 'band': '2ghz'}
        with mock.patch.object(dut_client, 'nm', side_effect=RuntimeError('nmcli failed with exit 8')) as called:
            with self.assertRaisesRegex(RuntimeError, 'exit 8'):
                dut_client.directed_scan('wlan0', ap)
        self.assertEqual(called.call_count, 1)


class Stdin:
    """A request on stdin that records whether the scenario read it."""

    def __init__(self, text):
        self.text, self.read_by = text, []

    def read(self, *args):
        self.read_by.append('read')
        return self.text


def start_main(monkeypatch, capsys, argv):
    """Run wifi.py's main as python3 <dir>/wifi.py <argv> does; returns the exit code, reply, handler calls, stdin."""
    calls = []
    monkeypatch.setattr(dut_client, 'run', lambda request: calls.append(('join', request)) or {'seen': True})
    monkeypatch.setattr(dut_client, 'wait_link',
                        lambda request, expected: calls.append(('wait-' + expected, request)) or {'seen': True})
    monkeypatch.setattr(dut_client, 'release',
                        lambda request: calls.append(('release', request)) or {'seen': True})
    monkeypatch.setattr(dut_client, 'cleanup', lambda state: calls.append(('cleanup', state)))
    stdin = Stdin('{"session": "' + 'a' * 32 + '"}')
    monkeypatch.setattr(dut_client.sys, 'stdin', stdin)
    monkeypatch.setattr(dut_client.sys, 'argv', ['/var/tmp/fone/scenarios/wifi.py', *argv])
    code = dut_client.main()
    output = capsys.readouterr().out
    return code, (json.loads(output.splitlines()[-1]) if output else None), calls, stdin


def test_wifi_main_maps_actions_and_keeps_the_cleanup_entry(monkeypatch, capsys, tmp_path):
    request = {'session': 'a' * 32}
    for action in ('join', 'wait-down', 'wait-up', 'release'):
        code, reply, calls, stdin = start_main(monkeypatch, capsys, [action])
        assert (code, reply, calls) == (0, {'status': 'passed', 'value': {'seen': True}, 'error': None,
                                            'diagnostics': {}, 'steps': []}, [(action, request)]), action
        assert stdin.read_by == ['read']

    # The watchdog's entry: the command the rollback timer records, exactly as wifi.py arms it.
    session = tmp_path / 'fone-wifi-session'
    session.mkdir()
    state = session / 'state.json'
    state.write_text('{}')
    code, reply, calls, stdin = start_main(monkeypatch, capsys, ['--cleanup', str(state)])
    assert (code, reply, calls, stdin.read_by) == (0, None, [('cleanup', str(state))], [])
    assert not session.exists()

    # Anything else touches nothing: no join by default, no request read.
    for argv in ([], ['--wait-down'], ['--release'], ['run'], ['begin'], ['JOIN'], ['join', 'extra'],
                 ['--cleanup'], ['--cleanup', str(state), 'extra'], ['cleanup', str(state)]):
        code, reply, calls, stdin = start_main(monkeypatch, capsys, argv)
        assert (code, reply, calls, stdin.read_by) == (
            2, {'status': 'failed', 'value': None, 'error': 'Unexpected Wi-Fi scenario arguments',
                'error_code': 'refused', 'diagnostics': {}, 'steps': []}, [], []), argv


def test_wifi_main_replies_held_as_passed_and_keeps_the_failure_diagnostics(monkeypatch, capsys):
    def join(run):
        monkeypatch.setattr(dut_client, 'run', run)
        monkeypatch.setattr(dut_client.sys, 'stdin', Stdin('{}'))
        monkeypatch.setattr(dut_client.sys, 'argv', ['/var/tmp/fone/scenarios/wifi.py', 'join'])
        code = dut_client.main()
        return code, json.loads(capsys.readouterr().out.splitlines()[-1])

    held = {'held': True, 'session': 'a' * 32, 'connections': [], 'scans': []}
    assert join(lambda request: held) == (0, {'status': 'passed', 'value': held, 'error': None,
                                              'diagnostics': {}, 'steps': []})

    def failing(request):
        raise dut_client.WifiFailure('connection 1: loading profile: nmcli failed with exit 4',
                                     {'stage': 'connection 1: loading profile', 'scans': []})
    assert join(failing) == (1, {'status': 'failed', 'value': None,
                                 'error': 'WifiFailure: connection 1: loading profile: nmcli failed with exit 4',
                                 'diagnostics': {'stage': 'connection 1: loading profile', 'scans': []},
                                 'steps': []})

if __name__ == '__main__':
    unittest.main()
