"""Stateful RouterOS REST double for Wi-Fi fixtures and transfer tests."""
from collections import defaultdict
import json
from urllib.parse import urlsplit

import httpx

from fone_testing.infrastructure.equipment.mikrotik import MikroTik


class FakeRouter:
    def __init__(self, event=lambda _: None, *, fetch=True):
        self.tables = defaultdict(dict)
        self.records = self.tables['/interface/wifi']
        self.tables['/ip/vrf']['*main'] = {'.id': '*main', 'name': 'main'}
        self.tables['/ip/firewall/filter']['*default'] = {'.id': '*default', 'dynamic': 'false'}
        self.tables['/ipv6/firewall/filter']['*default'] = {'.id': '*default', 'dynamic': 'false'}
        self.calls = []
        self.sequence = 0
        self.event = event
        self.lose_create_reply = False
        self.fail_delete = False
        self.fetch = fetch
        self.dut = None
        self.station_bssid = '02:00:00:00:00:aa'
        self.station_dhcp = '192.168.88.1'
        self.station_address = '192.168.88.10/24'

    def connect(self, *args, **kwargs):
        return MikroTik(*args, **kwargs, transport=httpx.MockTransport(self))

    @staticmethod
    def _wire(value):
        return str(value).lower() if type(value) is bool else str(value)

    def _rows(self, menu):
        if menu == '/interface':
            return self.tables['/ip/vrf']
        if menu == '/interface/wifi/registration-table':
            return {key: {'interface': row['name'], 'authorized': True, 'mac-address': self.station_bssid}
                    for key, row in self.records.items() if row.get('configuration.mode') == 'station'
                    and not row['disabled']}
        if menu == '/ip/dhcp-client':
            return {key: {**row, 'address': self.station_address, 'dhcp-server': self.station_dhcp,
                          'status': 'bound'} for key, row in self.tables[menu].items()}
        if menu == '/ip/dhcp-server/lease' and self.dut and self.dut.address:
            return {'*lease': {'.id': '*lease', 'server': 'fo-wifi-test', 'dynamic': True,
                               'status': 'bound', 'address': self.dut.address,
                               'mac-address': '02:11:22:33:44:55'}}
        return self.tables[menu]

    def _get(self, menu, record, params):
        rows = self._rows(menu)
        properties = params.get('.proplist', '').split(',')
        def view(row):
            return {key: self._wire(value) for key, value in row.items() if not properties[0] or key in properties}
        if record:
            if record in rows:
                if menu == '/interface/wifi':
                    self.event('wifi-readback')
                return httpx.Response(200, json=view(rows[record]))
            return httpx.Response(404, json={'error': 404})
        return httpx.Response(200, json=[
            view(row) for row in rows.values()
            if all(self._wire(row.get(key)) == value for key, value in params.items() if key != '.proplist')
        ])

    def __call__(self, request):
        path = request.url.path.removeprefix('/rest')
        menu, record = path.rsplit('/', 1) if path.rsplit('/', 1)[-1].startswith('*') else (path, None)
        fields = json.loads(request.content) if request.content else {}
        self.calls.append((request.method, path, dict(request.url.params), fields))
        if request.method == 'GET':
            if menu == '/system/device-mode':
                return httpx.Response(200, json={'fetch': self._wire(self.fetch)})
            return self._get(menu, record, request.url.params)
        if request.method == 'POST' and menu == '/tool/fetch':
            target = urlsplit(fields['url'])
            nonce, index = target.path.strip('/').split('/')
            data = (f'{nonce}d{index}:' * 512)[:16384]
            if self.dut:
                data = self.dut.serve_fetch(target.hostname, target.port, nonce, int(index), fields['http-data'])
            return httpx.Response(200, json=[{'.section': '0', 'status': 'finished', 'data': data}])
        if request.method == 'PUT':
            self.sequence += 1
            record = f'*{self.sequence:X}'
            row = {**fields, '.id': record}
            if menu == '/interface/wifi':
                row.setdefault('mac-address', f'02:00:00:00:00:{self.sequence:02x}')
                self.event('wifi-create')
            self.tables[menu][record] = row
            if self.lose_create_reply:
                self.lose_create_reply = False
                raise httpx.ReadTimeout('Synthetic lost REST reply', request=request)
            return httpx.Response(201, json=row)
        if record not in self.tables[menu]:
            return httpx.Response(404, json={'error': 404})
        if request.method == 'PATCH':
            self.tables[menu][record].update(fields)
            if menu == '/interface/wifi':
                self.event('wifi-update')
                if self.dut:
                    self.dut.ap_updated(record)
            return httpx.Response(200, json=self.tables[menu][record])
        if request.method == 'DELETE':
            if menu == '/interface/wifi':
                self.event('wifi-delete')
                if self.fail_delete:
                    return httpx.Response(503, json={'error': 503, 'message': 'Synthetic cleanup failure'})
            del self.tables[menu][record]
            return httpx.Response(204)
        raise AssertionError(f'Unexpected request {request.method} {path}')
