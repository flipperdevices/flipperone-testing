import json
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
import unittest
import tempfile
from unittest import mock

import httpx

from fone_testing.agents.linux import wifi as dut_client
from fone_testing.domains.networking.wifi.router import WifiRouter
from fone_testing.pytest_plugin.fixtures.wifi import wifi_ap, wifi_router
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.wifi_rest import FakeRouter


class WifiRestFixtureTests(unittest.TestCase):
    def test_station_checks_bssid_and_dhcp_and_removes_only_its_resources(self):
        for bssid, server, error in (
            ('02:00:00:00:00:AA', '192.168.88.1', None),
            ('02:00:00:00:00:02', '192.168.88.1', 'another BSSID'),
            ('02:00:00:00:00:AA', '192.168.88.2', 'another server'),
        ):
            with self.subTest(error=error):
                backing = FakeRouter()
                backing.station_bssid = bssid
                backing.station_dhcp = server
                with backing.connect('https://router.test', username='test', password='test') as rest:
                    router = WifiRouter(rest, lambda _: None)
                    try:
                        args = dict(band='2ghz', bssid='02:00:00:00:00:aa',
                                    dhcp_server='192.168.88.1', security='open')
                        if error:
                            with self.assertRaisesRegex(Failure, error):
                                router.connect_station('DUT AP', **args)
                        else:
                            station = router.connect_station('DUT AP', **args)
                            self.assertEqual(station['bssid'], args['bssid'])
                            result = router.station_exchange(port=40000, nonce='a' * 32)
                            self.assertEqual(result['upload_bytes'], 262144)
                            fetches = [fields for verb, path, _, fields in backing.calls
                                       if (verb, path) == ('POST', '/tool/fetch')]
                            self.assertEqual(len(fetches), 16)
                            self.assertTrue(fetches[0]['address'].startswith('@fo-rest-vrf-'))
                    finally:
                        router.close()
                self.assertEqual(backing.records, {})
                self.assertEqual(set(backing.tables['/ip/vrf']), {'*main'})
                self.assertEqual(set(backing.tables['/ip/firewall/filter']), {'*default'})
                self.assertEqual(set(backing.tables['/ipv6/firewall/filter']), {'*default'})
                self.assertEqual(backing.tables['/ip/dhcp-client'], {})

    def test_assigns_fresh_bssids_to_new_access_points(self):
        backing = FakeRouter()
        addresses = []
        with backing.connect('https://router.test', username='test', password='test') as router:
            for name in ('first', 'second'):
                with router.create_access_point(name=name, ssid=name, radio='wifi2', bridge='test-bridge',
                                                passphrase='test-password') as ap:
                    self.assertRegex(ap.bssid, r'^02(?::[0-9a-f]{2}){5}$')
                    addresses.append(ap.bssid)
        self.assertEqual(len(set(addresses)), 2)
        self.assertEqual(addresses, [fields.get('mac-address') for verb, _, _, fields in backing.calls
                                     if verb == 'PUT'])
        self.assertFalse(backing.records)

    def test_removes_ap_when_router_returns_a_different_bssid(self):
        backing = FakeRouter()
        with backing.connect('https://router.test', username='test', password='test') as router:
            create = router.create

            def substitute_address(menu, fields):
                return create(menu, {**fields, 'mac-address': '06:00:00:00:00:01'})

            with mock.patch.object(router, 'create', side_effect=substitute_address):
                with self.assertRaisesRegex(Failure, 'did not confirm the assigned'):
                    with router.create_access_point(name='unexpected', ssid='unexpected', radio='wifi2',
                                                    bridge='test-bridge', passphrase='test-password'):
                        self.fail('An AP with the wrong BSSID was returned')
        self.assertFalse(backing.records)

    def test_configures_same_access_point_and_cleans_up_after_renaming(self):
        backing = FakeRouter()
        with backing.connect('https://router.test', username='test', password='test') as router:
            with router.create_access_point(name='before', radio='wifi2', bridge='test-bridge',
                                            ssid='original', passphrase='initial-password', hidden=True) as ap:
                configured = router.configure_access_point(
                    ap.id, name='after', ssid='renamed', passphrase='changed-password', hidden=False,
                )
                self.assertEqual(configured, ap)
                writes = [fields for verb, _, _, fields in backing.calls if verb == 'PATCH']
                self.assertEqual(writes, [{
                    'name': 'after', 'configuration.ssid': 'renamed', 'security.passphrase': 'changed-password',
                    'configuration.hide-ssid': False,
                }])
                router.disable_access_point(ap.id)
                with mock.patch.object(router, 'update'):
                    with self.assertRaisesRegex(Failure, r'configuration\.ssid'):
                        router.configure_access_point(ap.id, ssid='unconfirmed')
                    with self.assertRaisesRegex(Failure, r'configuration\.hide-ssid'):
                        router.configure_access_point(ap.id, hidden=True)
                    with self.assertRaisesRegex(Failure, 'disabled'):
                        router.enable_access_point(ap.id)
        self.assertEqual(backing.records, {})

    def test_lost_ap_creation_response_removes_only_the_owned_interface(self):
        backing = FakeRouter()
        backing.records['*F'] = {'.id': '*F', 'name': 'foreign', 'comment': 'another test'}
        backing.lose_create_reply = True
        reporting = SimpleNamespace(register_secret=lambda _: None, step=lambda _: nullcontext())
        with backing.connect('https://router.test', username='test', password='test') as rest:
            with self.assertRaises(httpx.ReadTimeout):
                with contextmanager(wifi_ap.__wrapped__)(rest, reporting) as create:
                    create('test', security='open', passphrase='')
        self.assertEqual(set(backing.records), {'*F'})

    def test_station_isolation_stays_in_place_if_disable_fails(self):
        backing = FakeRouter()
        with backing.connect('https://router.test', username='test', password='test') as rest:
            router = WifiRouter(rest, lambda _: None)
            router.connect_station('DUT AP', band='2ghz', bssid=backing.station_bssid,
                                   dhcp_server=backing.station_dhcp, security='open')
            with mock.patch.object(rest, 'update', side_effect=httpx.ReadTimeout('cannot disable station')):
                with self.assertRaises(httpx.ReadTimeout):
                    router.close()
            self.assertTrue(backing.records)
            self.assertEqual(len(backing.tables['/ip/vrf']), 2)
            self.assertGreater(len(backing.tables['/ip/firewall/filter']), 1)
            router.close()
        self.assertFalse(backing.records)
        self.assertEqual(set(backing.tables['/ip/vrf']), {'*main'})

    def test_missing_rest_configuration_is_an_error(self):
        with mock.patch.dict('os.environ', {}, clear=True), self.assertRaisesRegex(Failure, 'FONE_WIFI_URL'):
            next(wifi_router.__wrapped__())


class WifiAgentTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
