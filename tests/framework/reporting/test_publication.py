import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import fone_testing.reporting.allure.publication as publish
from fone_testing.reporting.allure.config import report_prefix


class S3Error(Exception):
    def __init__(self, code, message="untrusted service body"):
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}}


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.writes = []

    def put_object(self, **request):
        self.writes.append(request)
        key = (request["Bucket"], request["Key"])
        if key in self.objects:
            raise S3Error("PreconditionFailed")
        self.objects[key] = request
        return {}

    def head_object(self, **request):
        value = self.objects[(request["Bucket"], request["Key"])]
        return {"Metadata": value["Metadata"], "ContentLength": len(value["Body"])}


class Response(io.BytesIO):
    def __init__(self, data, status=200, length=None):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Length": str(len(data) if length is None else length)}


class PublishReport(unittest.TestCase):
    def test_key_requires_positive_ids_and_nontraversing_prefix(self):
        self.assertEqual(publish.object_key("reports/linux", "123", "2"),
                         "reports/linux/123/2/index.html")
        for run_id, attempt in ((None, "1"), ("", "1"), ("../1", "1"), ("0", "1"),
                                ("1", "-1"), ("1\nother=x", "1")):
            with self.subTest(run_id=run_id, attempt=attempt), self.assertRaises(publish.PublicationError):
                publish.object_key("reports", run_id, attempt)
        for prefix in ("", "/reports", "reports/", "reports//x", "../reports", "reports/../x", "reports/./x"):
            with self.subTest(prefix=prefix), self.assertRaises(publish.PublicationError):
                publish.object_key(prefix, "1", "1")

    def test_public_url_has_no_credentials_or_output_injection(self):
        self.assertEqual(publish.public_url(publish.DEFAULT_BUCKET, publish.DEFAULT_REGION, None, "x/index.html"),
            "https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/x/index.html")
        for base in ("http://example.com", "https://key:secret@example.com", "https://example.com/?token=x",
                     "https://example.com/#x", "https://example.com/../x", "https://example.com\nurl=x"):
            with self.subTest(base=base), self.assertRaises(publish.PublicationError):
                publish.public_url(publish.DEFAULT_BUCKET, publish.DEFAULT_REGION, base, "x")

    def test_conditional_upload_and_identical_retry_never_overwrite_different_data(self):
        client, body = FakeS3(), b"<!doctype html><html>report</html>"
        digest = hashlib.sha256(body).hexdigest()
        self.assertFalse(publish.put_report(client, "bucket", "key", body, digest))
        request = client.writes[0]
        self.assertEqual(request["IfNoneMatch"], "*")
        self.assertEqual(request["ServerSideEncryption"], "AES256")
        self.assertEqual(request["ContentType"], "text/html; charset=utf-8")
        self.assertEqual(request["ContentDisposition"], "inline")
        self.assertNotIn("ACL", request)
        self.assertTrue(publish.put_report(client, "bucket", "key", body, digest))
        with self.assertRaises(publish.PublicationError):
            publish.put_report(client, "bucket", "key", b"different", "0" * 64)
        self.assertEqual(client.objects[("bucket", "key")]["Body"], body)

    def test_public_get_requires_full_exact_content(self):
        body = b"<html>report</html>"
        publish.verify_public("https://example.com/report", body, opener=lambda *_a, **_k: Response(body))
        for received, status, length in ((b"<html>SECRET</html>", 200, len(body)),
                                          (body + b"extra", 200, len(body)),
                                          (body, 403, len(body)), (body, 200, len(body) + 1)):
            with self.subTest(status=status, received=received), self.assertRaises(publish.PublicationError):
                publish.verify_public("https://example.com/report", body,
                    opener=lambda *_a, **_k: Response(received, status, length))

    def test_public_get_has_an_overall_time_budget(self):
        with patch.object(publish.time, "monotonic", side_effect=(0, 31)), self.assertRaises(publish.PublicationError):
            publish.verify_public("https://example.com/report", b"report",
                                  opener=lambda *_a, **_k: Response(b"report"))

    def invoke(self, directory, *, client=None, verification=None, extra=(), extra_env=None):
        root = Path(directory)
        html, state = root / "index.html", root / "report-publication.json"
        if not html.exists():
            html.write_text("<!doctype html><html>report</html>")
        environment = {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2",
                       "GITHUB_OUTPUT": str(root / "github-output"),
                       "GITHUB_STEP_SUMMARY": str(root / "github-summary"),
                       "AWS_ACCESS_KEY_ID": "EXAMPLE_ACCESS", "AWS_SECRET_ACCESS_KEY": "EXAMPLE_SECRET",
                       **(extra_env or {})}
        with patch.dict(publish.os.environ, environment, clear=True), \
             patch.object(publish, "make_client", return_value=client or FakeS3()), \
             patch.object(publish, "verify_public", side_effect=verification):
            code = publish.main(["--input", str(html), "--output", str(state), *extra])
        return code, root, json.loads(state.read_text())

    def test_success_outputs_url_only_after_public_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            code, root, state = self.invoke(directory)
            self.assertEqual(code, 0)
            self.assertEqual(state["status"], "published")
            self.assertEqual(state["key"], "runner-logs/flipperone-system-tests/allure/nightly-linux/123/2/index.html")
            self.assertEqual((root / "github-output").read_text(), f"report_url={state['report_url']}\n")
            self.assertIn("S3 report publication: **published**", (root / "github-summary").read_text())

    def evidence(self, directory):
        from fone_testing.reporting.evidence.archive import package
        from fone_testing.reporting.evidence.sanitize import Sanitizer
        root = Path(directory)
        source, native = root / 'source', root / 'native'
        source.mkdir(); native.mkdir()
        (source / 'console.log').write_text('Final console context')
        inventory = package(source, native, root / 'evidence', Sanitizer())
        (root / 'generation-audit.json').write_text(json.dumps({'evidence': inventory}))
        (root / 'index.html').write_text('<!doctype html><html><body>'
            '<a href="evidence/run-evidence.zip" download>Full diagnostics</a>'
            '<a href="evidence/evidence-index.json" download>File index</a></body></html>')

    def test_evidence_is_published_before_html_and_identical_retries_are_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            self.evidence(directory)
            client, verified = FakeS3(), []
            def verify(url, body, **kwargs):
                verified.append(url)
                self.assertEqual(len(client.objects), len(verified))
                self.assertEqual(client.writes[-1]['Body'], body)
            code, root, state = self.invoke(directory, client=client, verification=verify)
            self.assertEqual(code, 0)
            self.assertEqual([row['Key'].split('/')[-1] for row in client.writes],
                             ['run-evidence.zip', 'evidence-index.json', 'index.html'])
            self.assertEqual(len(state['evidence']), 2)
            self.assertEqual(client.writes[0]['ContentType'], 'application/zip')
            self.assertIn('attachment', client.writes[0]['ContentDisposition'])
            self.assertEqual(verified[-1], state['report_url'])
            code, _, state = self.invoke(directory, client=client)
            self.assertEqual(code, 0)
            self.assertTrue(state['idempotent'])
            self.assertTrue(all(row['idempotent'] for row in state['evidence']))

    def test_stack_is_verified_and_opens_inline_and_cannot_be_substituted(self):
        from fone_testing.reporting.allure.mcu_crashes import write_stacks
        from fone_testing.reporting.evidence.sanitize import Sanitizer
        with tempfile.TemporaryDirectory() as directory:
            self.evidence(directory)
            root = Path(directory)
            audit = root / 'generation-audit.json'
            data = json.loads(audit.read_text())
            data['evidence']['stacks'] = write_stacks(root / 'evidence', ['#0 crash()'], Sanitizer())
            audit.write_text(json.dumps(data))
            client, verified = FakeS3(), []
            code, _, state = self.invoke(directory, client=client,
                verification=lambda url, body, **kwargs: verified.append(url))
            self.assertEqual(code, 0)
            stack = client.writes[-2]
            self.assertTrue(stack['Key'].endswith('/123/2/evidence/mcu-crash-1.txt'))
            self.assertEqual(stack['ContentDisposition'], 'inline')
            self.assertEqual(stack['ContentType'], 'text/plain; charset=utf-8')
            self.assertEqual(stack['Body'], b'#0 crash()')
            self.assertEqual(verified[-2], state['evidence'][-1]['url'])
            (root / 'evidence/mcu-crash-1.txt').write_text('#1 crash()')
            client = FakeS3()
            self.assertEqual(self.invoke(directory, client=client)[0], 1)
            self.assertFalse(client.writes)

    def test_missing_or_changed_evidence_is_rejected_before_upload(self):
        for change in ('missing', 'changed', 'copied-html', 'missing-audit', 'missing-index'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                self.evidence(directory)
                archive = Path(directory) / 'evidence/run-evidence.zip'
                if change == 'missing':
                    archive.unlink()
                elif change == 'changed':
                    archive.write_bytes(b'changed archive')
                elif change == 'missing-audit':
                    (Path(directory) / 'generation-audit.json').unlink()
                elif change == 'missing-index':
                    (archive.parent / 'evidence-index.json').unlink()
                else:
                    (Path(directory) / 'generation-audit.json').unlink()
                    archive.unlink()
                    (archive.parent / 'evidence-index.json').unlink()
                    archive.parent.rmdir()
                client = FakeS3()
                code, root, state = self.invoke(directory, client=client)
                self.assertEqual(code, 1)
                self.assertEqual(client.writes, [])
                self.assertNotIn('report_url', state)
                self.assertFalse((root / 'github-output').exists())

    def test_failed_public_evidence_verification_prevents_html_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            self.evidence(directory)
            client = FakeS3()
            error = HTTPError('https://example.com/evidence', 403, 'Denied', {}, io.BytesIO())
            code, root, state = self.invoke(directory, client=client, verification=error)
            self.assertEqual(code, 1)
            self.assertEqual(len(client.writes), 1)
            self.assertTrue(client.writes[0]['Key'].endswith('/evidence/run-evidence.zip'))
            self.assertEqual(state['stage'], 'evidence-verification')
            self.assertNotIn('report_url', state)
            self.assertFalse((root / 'github-output').exists())

    def test_configured_prefix_matches_report_link_and_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            client = FakeS3()
            with patch.dict(publish.os.environ, {'FONE_REPORT_S3_PREFIX': 'reports/custom'}, clear=True):
                prefix = report_prefix('mcu-smoke')
                expected_url = publish.public_url(publish.DEFAULT_BUCKET, publish.DEFAULT_REGION,
                                                None, publish.object_key(prefix, '123', '2'))
            code, _, state = self.invoke(directory, client=client, extra=('--suite', 'mcu-smoke'),
                                        extra_env={'FONE_REPORT_S3_PREFIX': 'reports/custom'})
            self.assertEqual(code, 0)
            self.assertEqual(state['report_url'], expected_url)
            self.assertEqual(client.writes[0]['Key'], 'reports/custom/mcu-smoke/123/2/index.html')

    def test_explicit_prefix_overrides_the_shared_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            code, _, state = self.invoke(directory, extra=('--prefix', 'reports/override'))
            self.assertEqual(code, 0)
            self.assertEqual(state['key'], 'reports/override/123/2/index.html')

    def test_403_has_failed_state_and_no_url_or_service_body(self):
        with tempfile.TemporaryDirectory() as directory:
            error = HTTPError("https://example.com", 403, "EXAMPLE_SECRET", {}, io.BytesIO(b"EXAMPLE_ACCESS"))
            code, root, state = self.invoke(directory, verification=error)
            self.assertEqual(code, 1)
            self.assertEqual(state["status"], "failed")
            self.assertTrue(state["uploaded"])
            self.assertNotIn("report_url", state)
            self.assertFalse((root / "github-output").exists())
            combined = json.dumps(state) + (root / "github-summary").read_text()
            self.assertIn("HTTP 403", combined)
            self.assertNotIn("EXAMPLE_SECRET", combined)
            self.assertNotIn("EXAMPLE_ACCESS", combined)

    def test_upload_failure_has_no_public_url_and_hides_exception_body(self):
        client = FakeS3()
        client.put_object = lambda **_kwargs: (_ for _ in ()).throw(
            S3Error("AccessDenied", "EXAMPLE_SECRET EXAMPLE_ACCESS"))
        with tempfile.TemporaryDirectory() as directory:
            code, root, state = self.invoke(directory, client=client)
            self.assertEqual(code, 1)
            self.assertEqual(state["stage"], "upload")
            self.assertEqual(state["error"], "S3 request failed (AccessDenied)")
            self.assertFalse((root / "github-output").exists())

    def test_invalid_configuration_still_records_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            code, root, state = self.invoke(directory, extra=("--run-id", "../other"))
            self.assertEqual(code, 1)
            self.assertEqual(state["status"], "failed")
            self.assertEqual(state["stage"], "configuration")
            self.assertFalse((root / "github-output").exists())


if __name__ == "__main__":
    unittest.main()
