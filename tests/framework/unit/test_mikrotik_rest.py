import json
import unittest
from types import MappingProxyType

import httpx

from fone_testing.infrastructure.equipment.mikrotik.rest import MikroTik
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.wifi_rest import FakeRouter


class MikroTikTests(unittest.TestCase):
    def test_rejects_plaintext_rest_url(self):
        with self.assertRaisesRegex(ValueError, 'HTTPS'):
            MikroTik('http://router.test/rest', username='user', password='pass')

    def test_reads_and_writes_use_routeros_methods_and_paths(self):
        pending = iter([
            ('GET', '/rest/interface/wifi', None, 200, [{'.id': '*A', 'disabled': 'false'}]),
            ('PUT', '/rest/interface/wifi', {'name': 'test-ap'}, 201, {'.id': '*B'}),
            ('PATCH', '/rest/interface/wifi/*B', {'disabled': True}, 200, {'disabled': 'true'}),
            ('DELETE', '/rest/interface/wifi/*B', None, 204, None),
            ('GET', '/rest/interface/vlan', None, 200, []),
        ])

        def respond(request):
            method, path, fields, status, data = next(pending)
            self.assertEqual((request.method, request.url.host, request.url.path), (method, 'router.test', path))
            self.assertEqual(request.headers['Authorization'], 'Basic dXNlcjpwYXNz')
            if fields is not None:
                self.assertEqual(json.loads(request.content), fields)
            if path == '/rest/interface/wifi' and method == 'GET':
                self.assertEqual(dict(request.url.params), {'.proplist': '.id,disabled'})
            if status == 204:
                return httpx.Response(status)
            return httpx.Response(status, json=data)

        with MikroTik('https://router.test/rest/', username='user', password='pass',
                      transport=httpx.MockTransport(respond)) as router:
            self.assertEqual(router.get('/interface/wifi', params={'.proplist': '.id,disabled'}),
                             [{'.id': '*A', 'disabled': 'false'}])
            created = router.create('/interface/wifi', MappingProxyType({'name': 'test-ap'}))
            record = '/interface/wifi/' + created['.id']
            self.assertEqual(router.update(record, {'disabled': True}), {'disabled': 'true'})
            self.assertIsNone(router.delete(record))
            self.assertEqual(router.get('/interface/vlan'), [])
        self.assertEqual(list(pending), [])

    def test_http_errors_are_exposed_with_original_response(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(404, json={'error': 404, 'message': 'Not Found'})

        with MikroTik('https://router.test', username='user', password='pass',
                      transport=httpx.MockTransport(respond)) as router:
            with self.assertRaises(httpx.HTTPStatusError) as error:
                router.delete('/interface/wifi/*B')
        self.assertEqual(error.exception.response.status_code, 404)
        self.assertEqual(error.exception.response.json()['message'], 'Not Found')
        self.assertEqual(len(requests), 1)

    def test_timeout_is_exposed_without_retrying_a_write(self):
        timeouts = []

        def respond(request):
            timeouts.append(request.extensions['timeout']['read'])
            raise httpx.ReadTimeout('timeout', request=request)

        with MikroTik('https://router.test', username='user', password='pass', timeout=2,
                      transport=httpx.MockTransport(respond)) as router:
            with self.assertRaises(httpx.ReadTimeout):
                router.create('/interface/wifi', {'name': 'test-ap'})
        self.assertEqual(timeouts, [2])

    def test_leased_clients_cannot_mutate_each_others_resources(self):
        fake = FakeRouter()
        kwargs = {'username': 'test', 'password': 'test'}
        with fake.connect('https://router.test', **kwargs) as first, fake.connect('https://router.test', **kwargs) as second:
            with second.leased():
                other = second.create('/interface/wifi', {'name': 'second'})['.id']
                with first.leased():
                    own = first.create('/interface/wifi', {'name': 'first'})['.id']
                    with self.assertRaisesRegex(Failure, 'another lease'):
                        first.delete('/interface/wifi/' + other)
                    first.update('/interface/wifi/' + own, {'disabled': True})
                    self.assertTrue(fake.records[own]['disabled'])
                self.assertEqual(set(fake.records), {other})
            self.assertFalse(fake.records)


if __name__ == '__main__':
    unittest.main()
