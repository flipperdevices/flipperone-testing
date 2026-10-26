"""Stateful transport for client/fixture tests; no RouterOS or network access."""
from fone_testing.infrastructure.equipment.mikrotik import RouterError


class FakeBroker:
    def __init__(self, event=lambda _: None):
        self.owner = None
        self.aps = {}
        self.calls = []
        self.event = event
        self.lose_response = None
        self.fail_release = False

    def __call__(self, q):
        self.calls.append(q.copy())
        op = q['operation']
        result = {}
        if op == 'acquire' and self.owner is None:
            self.owner = q['token']
            result = {'gateway': '172.31.250.1', 'subnet': '172.31.250.0/24', 'schema': 1}
            self.event('wifi-acquire')
        elif op == 'release' and self.owner is None:
            pass
        elif self.owner != q['token']:
            return {'request': q['request'], 'ok': False, 'error': 'foreign lease'}
        elif op == 'release':
            self.event('wifi-release')
            if self.fail_release:
                raise RouterError('Synthetic cleanup failure; watchdog remains armed')
            self.owner = None
            self.aps.clear()
        elif op == 'create':
            name = 'fone-wifi-' + q['request'][:8]
            self.aps[name] = q.copy()
            result = {'name': name, 'bssid': '02:00:00:00:00:' + f'{len(self.aps):02x}'}
        elif op == 'update':
            self.aps[q['name']].update(q)
            result = {'name': q['name'], 'bssid': '02:00:00:00:00:01'}
        elif op == 'remove':
            del self.aps[q['name']]
        elif op == 'status':
            result = {'aps': list(self.aps)}
        if op == self.lose_response:
            self.lose_response = None
            raise RouterError('Synthetic lost SSH response')
        return {'ok': True, 'request': q['request'], 'result': result}
