"""Stateful RouterOS REST double for fixture and qualification tests."""
import json

import httpx

from fone_testing.infrastructure.equipment.mikrotik.rest import MikroTik


class FakeRouter:
    def __init__(self, event=lambda _: None):
        self.records = {}
        self.calls = []
        self.sequence = 0
        self.event = event
        self.lose_create_reply = False
        self.fail_delete = False

    def connect(self, *args, **kwargs):
        return MikroTik(*args, **kwargs, transport=httpx.MockTransport(self))

    def __call__(self, request):
        path = request.url.path
        fields = json.loads(request.content) if request.content else {}
        self.calls.append((request.method, path, dict(request.url.params), fields))
        menu = '/rest/interface/wifi'
        if path == menu:
            if request.method == 'GET':
                name = request.url.params.get('name')
                rows = [ap for ap in self.records.values() if name is None or ap['name'] == name]
                return httpx.Response(200, json=rows)
            if request.method == 'PUT':
                self.sequence += 1
                record_id = f'*{self.sequence:X}'
                record = dict(fields, **{'.id': record_id, 'mac-address': f'02:00:00:00:00:{self.sequence:02x}'})
                self.records[record_id] = record
                self.event('wifi-create')
                if self.lose_create_reply:
                    self.lose_create_reply = False
                    raise httpx.ReadTimeout('Synthetic lost REST reply', request=request)
                return httpx.Response(201, json=record)
        record_id = path.removeprefix(menu + '/')
        if record_id not in self.records:
            return httpx.Response(404, json={'error': 404, 'message': 'Not Found'})
        if request.method == 'GET':
            self.event('wifi-readback')
            return httpx.Response(200, json=self.records[record_id])
        if request.method == 'PATCH':
            self.event('wifi-update')
            self.records[record_id].update(fields)
            return httpx.Response(200, json=self.records[record_id])
        if request.method == 'DELETE':
            self.event('wifi-delete')
            if self.fail_delete:
                return httpx.Response(503, json={'error': 503, 'message': 'Synthetic cleanup failure'})
            del self.records[record_id]
            return httpx.Response(204)
        raise AssertionError(f'Unexpected request {request.method} {path}')
