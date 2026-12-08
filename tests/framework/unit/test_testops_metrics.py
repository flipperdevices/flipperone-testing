"""Metric attachments preserve measured values without changing qualification results."""
import json
from pathlib import Path
import tempfile
import unittest

from fone_testing.reporting.testops.metrics import bundle, publish


class FakeClient:
    def __init__(self):
        self.files = {}
        self.uploads = 0
        self.links = [{'name': 'Existing link', 'url': 'https://example.test/existing'}]
        self.project = 397

    def request(self, method, path, data=None, content_type=None, *, raw=False):
        if path == '/api/launch/51028':
            if method == 'PATCH':
                self.links = json.loads(data)['links']
            return {'projectId': self.project, 'links': self.links}
        if path.startswith('/api/launch/attachment?'):
            return {'content': [{'id': k, 'name': v[0]} for k, v in self.files.items()], 'last': True}
        if path.endswith('/content'):
            return self.files[int(path.split('/')[-2])][1]
        raise AssertionError((method, path))

    def upload(self, launch_id, name, mime, content):
        self.uploads += 1
        identity = len(self.files) + 1
        self.files[identity] = (name, content)
        return {'id': identity, 'name': name}


class TestOpsMetrics(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        native = self.root / 'allure-results'
        native.mkdir()
        self.audit = {'suite': 'nightly-linux', 'profile_id': 'cpu120-example',
                      'run': {'id': '123'}, 'metrics': [
                          {'key': 'cpu120-example.cpu.peak_temperature_c', 'value': 84.999, 'start': 100, 'stop': 200},
                          {'key': 'cpu120-example.diagnostics.rx_drops', 'value': 0, 'start': 100, 'stop': 200}]}
        self.save_audit()
        (self.root / 'testops.json').write_text(json.dumps({
            'project_id': 397, 'launch_url': 'https://flipper.testops.cloud/launch/51028'}))
        (native / 'fixture-container.json').write_text(json.dumps({'afters': [{'attachments': [
            {'name': 'Temperature over time', 'source': 'temperature-attachment.svg', 'type': 'image/svg+xml'}]}]}))
        (native / 'temperature-attachment.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"><title>Temperature</title></svg>')

    def save_audit(self):
        (self.root / 'audit.json').write_text(json.dumps(self.audit))

    def test_bundle_keeps_zeros_missing_values_units_and_no_extra_tests(self):
        document, files = bundle(self.root, 'https://example.test/report.html')
        rows = {m['metric']: m for m in document['metrics']}
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows['cpu.peak_temperature_c']['value'], 84.999)
        self.assertEqual(rows['cpu.peak_temperature_c']['unit'], '°C')
        self.assertEqual(rows['diagnostics.rx_drops']['value'], 0)
        self.assertEqual(rows['diagnostics.rx_drops']['state'], 'measured')
        self.assertIsNone(rows['ufs.read_mib_s']['value'])
        self.assertEqual(rows['ufs.read_mib_s']['state'], 'missing')
        self.assertEqual(len(files), 4)
        self.assertIn(b'https://example.test/report.html', files['nightly-metrics.html'][1])
        self.assertIn(b'Missing', files['nightly-metrics.html'][1])
        self.assertEqual(list((self.root / 'allure-results').glob('*-result.json')), [])

    def test_publish_reads_back_files_preserves_links_and_is_idempotent(self):
        client = FakeClient()
        first = publish(self.root, client, report_url='https://example.test/report.html')
        second = publish(self.root, client, report_url='https://example.test/report.html')
        self.assertEqual(first, second)
        self.assertEqual(client.uploads, 4)
        self.assertEqual(first['metric_count'], 2)
        self.assertEqual(len(client.links), 2)
        self.assertEqual(client.links[0]['name'], 'Existing link')
        client.files[1] = (client.files[1][0], b'wrong content')
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            publish(self.root, client, report_url='https://example.test/report.html')
        self.assertEqual(client.uploads, 4)

    def test_temperature_uses_final_diagnostics_including_graphs_omitted_from_html(self):
        directory = self.root / 'run-diagnostics'
        directory.mkdir()
        graph = '<svg xmlns="http://www.w3.org/2000/svg"><title>Final temperature</title></svg>'
        (directory / 'temperature-over-time.svg').write_text(graph)
        for key in ('diagnostic_attachments', 'diagnostics_omitted_from_html'):
            with self.subTest(key=key):
                self.audit.pop('diagnostic_attachments', None)
                self.audit[key] = [{'name': 'temperature-over-time.svg'}]
                self.save_audit()
                _, files = bundle(self.root)
                self.assertIn(b'Final temperature', files['nightly-temperature.svg'][1])

    def test_rerun_metrics_coexist_in_one_launch_and_replay_source_attempt(self):
        client = FakeClient()
        self.audit['run']['attempt'] = '1'
        self.save_audit()
        first = publish(self.root, client, report_url='https://example.test/123/1/index.html')
        original = dict(client.files)
        self.audit['run']['attempt'] = '2'
        self.audit['metrics'][0]['value'] = 70
        self.save_audit()
        url = 'https://example.test/123/2/index.html'
        second = publish(self.root, client, report_url=url)
        replay = publish(self.root, client, report_url=url)
        self.assertEqual(second, replay)
        self.assertEqual(client.uploads, 8)
        self.assertTrue(all(client.files[key] == value for key, value in original.items()))
        self.assertTrue(all('123-attempt-1' in item['name'] for item in first['attachments']))
        self.assertTrue(all('123-attempt-2' in item['name'] for item in second['attachments']))
        self.assertTrue(second['temperature_graph'])
        self.assertEqual(len(client.links), 3)
        client.files[5] = (client.files[5][0], b'changed content')
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            publish(self.root, client, report_url=url)
        self.assertEqual(client.uploads, 8)

    def test_wrong_project_and_nonfinite_or_duplicate_measurements_fail(self):
        client = FakeClient()
        client.project = 999
        with self.assertRaisesRegex(ValueError, 'another project'):
            publish(self.root, client)
        self.assertEqual(client.uploads, 0)
        self.audit['metrics'][0]['value'] = float('nan')
        self.save_audit()
        with self.assertRaisesRegex(ValueError, 'Invalid JSON evidence'):
            bundle(self.root)
        self.audit['metrics'][0]['value'] = 1
        self.audit['metrics'].append(self.audit['metrics'][0])
        self.save_audit()
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            bundle(self.root)

    def test_temperature_attachment_cannot_escape_export_directory(self):
        native = self.root / 'allure-results'
        graph = native / 'temperature-attachment.svg'
        graph.unlink()
        outside = self.root / 'outside.svg'
        outside.write_text('<svg/>')
        graph.symlink_to(outside)
        with self.assertRaises(ValueError):
            bundle(self.root)
