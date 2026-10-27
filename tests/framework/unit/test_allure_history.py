import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import zipfile
from urllib.request import Request

from fone_testing.reporting.allure.history import SafeRedirect, read_archive, restore, seal, validate_history


class HistoryTests(unittest.TestCase):
    def test_chronology_and_finite_metrics(self):
        row = {"uuid": "one", "timestamp": 100, "metrics": {"cpu120-a.cpu.bogo_ops_per_second": 1.0}}
        self.assertEqual(validate_history(json.dumps(row).encode(), cutoff_ms=100), [row])
        for data in (b'{"uuid":"a","timestamp":NaN}',
                     b'{"uuid":"a","timestamp":2}\n{"uuid":"b","timestamp":1}',
                     b'{"uuid":"a","timestamp":1}\n{"uuid":"a","timestamp":2}'):
            with self.assertRaises(ValueError):
                validate_history(data)
        with self.assertRaises(ValueError):
            validate_history(json.dumps(row).encode(), cutoff_ms=99)

    def archive(self, history, manifest, extra=None):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("history.jsonl", history)
            archive.writestr("history-manifest.json", json.dumps(manifest))
            if extra:
                archive.writestr(extra, "ignored")
        return stream.getvalue()

    def test_archive_provenance_checksum_and_traversal(self):
        history = b'{"uuid":"one","timestamp":100,"metrics":{}}\n'
        expected = {"schema": 1, "suite": "mcu", "workflow_id": 1, "branch": "dev", "repository": "org/repo", "run_id": "1", "run_attempt": "1"}
        manifest = {**expected, "sha256": hashlib.sha256(history).hexdigest()}
        self.assertEqual(read_archive(self.archive(history, manifest), expected, cutoff_ms=101), history)
        for data in (self.archive(history, {**manifest, "branch": "main"}),
                     self.archive(history, {**manifest, "sha256": "wrong"}),
                     self.archive(history, manifest, "../secret")):
            with self.assertRaises(ValueError):
                read_archive(data, expected, cutoff_ms=101)

    def test_restore_rejects_different_branch_workflow_and_future_runs(self):
        current = {"id": 10, "workflow_id": 2, "head_branch": "dev", "head_repository": {"full_name": "org/repo"}, "created_at": "2026-10-15T12:00:00Z", "updated_at": "2026-10-15T12:30:00Z", "run_attempt": 1}
        prior = {**current, "id": 9, "created_at": "2026-10-15T11:00:00Z", "updated_at": "2026-10-15T11:30:00Z"}
        runs = [{**prior, "workflow_id": 3}, {**prior, "head_branch": "other"}, {**prior, "updated_at": "2026-10-15T12:05:00Z"}, current]
        client = Mock(token="not-a-secret")
        client.get.side_effect = [current, {"workflow_runs": runs}]
        with tempfile.TemporaryDirectory() as directory:
            result = restore(client, "mcu", "10", "1", Path(directory))
            self.assertEqual(result["status"], "empty")
            self.assertEqual((Path(directory) / "history.jsonl").read_bytes(), b"")
        self.assertEqual(client.get.call_count, 2)

    def test_seal_masks_sensitive_fields_and_keeps_metric_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            history, context = root / "history.jsonl", root / "selection.json"
            history.write_text(json.dumps({"uuid": "a", "timestamp": 1, "password": "hidden", "metrics": {"cpu120-a.metric": 2}}) + "\n")
            context.write_text(json.dumps({"current": {"schema": 1, "suite": "mcu", "workflow_id": 1, "branch": "dev", "repository": "org/repo", "run_id": "1", "run_attempt": "1"}}))
            manifest = seal(history, context)
            row = json.loads(history.read_text())
            self.assertNotIn("hidden", history.read_text())
            self.assertEqual(row["metrics"], {"cpu120-a.metric": 2})
            self.assertEqual(manifest["sha256"], hashlib.sha256(history.read_bytes()).hexdigest())

    def test_restore_uses_verified_prior_artifact(self):
        current = {"id": 10, "workflow_id": 2, "head_branch": "dev", "head_repository": {"full_name": "org/repo"}, "created_at": "2026-10-15T12:00:00Z", "updated_at": "2026-10-15T12:30:00Z", "run_attempt": 1}
        prior = {**current, "id": 9, "created_at": "2026-10-15T11:00:00Z", "updated_at": "2026-10-15T11:30:00Z"}
        history = b'{"uuid":"one","timestamp":100,"metrics":{"cpu120-a.metric":2}}\n'
        manifest = {"schema": 1, "suite": "mcu", "workflow_id": 2, "branch": "dev", "repository": "org/repo", "run_id": "9", "run_attempt": "1", "sha256": hashlib.sha256(history).hexdigest()}
        client = Mock(token="not-a-secret")
        client.get.side_effect = [current, {"workflow_runs": [prior]}, {"artifacts": [{"id": 3, "name": "allure-history-mcu-9-1", "expired": False, "size_in_bytes": 500}]}, self.archive(history, manifest)]
        with tempfile.TemporaryDirectory() as directory:
            result = restore(client, "mcu", "10", "1", Path(directory))
            self.assertEqual(result["status"], "restored")
            self.assertEqual(result["selected"]["artifact_id"], 3)
            self.assertEqual(json.loads((Path(directory) / "history.jsonl").read_text())["metrics"], {"cpu120-a.metric": 2})

    def test_artifact_redirect_drops_authorization(self):
        request = Request("https://api.github.com/example", headers={"Authorization": "Bearer private"})
        redirected = SafeRedirect().redirect_request(request, None, 302, "Found", {}, "https://artifacts.example/object")
        self.assertIsNone(redirected.get_header("Authorization"))
        self.assertEqual(request.get_header("Authorization"), "Bearer private")
        with self.assertRaises(ValueError):
            SafeRedirect().redirect_request(request, None, 302, "Found", {}, "http://artifacts.example/object")


if __name__ == "__main__":
    unittest.main()
