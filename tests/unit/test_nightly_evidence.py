import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SPEC = importlib.util.spec_from_file_location(
    "nightly_evidence", Path(__file__).parents[2] / "nightly/evidence.py")
evidence = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evidence)


class EvidenceExport(unittest.TestCase):
    def test_scrub_json_preserves_keys_even_when_password_is_user(self):
        source = {"username": "user", "user_count": 2, "nested": [{"password": "anything",
                  "description": "logged in as user"}], "ok": True}
        result = evidence.scrub_json(source, ("user",))
        self.assertEqual(result, {"username": "[redacted]", "user_count": 2,
            "nested": [{"password": "[redacted]", "description": "logged in as [redacted]"}], "ok": True})
        self.assertEqual(source["username"], "user")

    def test_scrub_multiline_literals_overlaps_and_default_credential_notices(self):
        text = "safe\nprefix first\nsecond suffix\nDefault credentials: user / unknown\nDEFAULT CREDENTIALS are hidden\nend"
        result = evidence.scrub_text(text, ("first\nsecond", "first", "", None))
        self.assertEqual(result, "safe\nprefix [redacted] suffix\n[redacted]\n[redacted]\nend")
        self.assertEqual(evidence.scrub_text("Default credentials: untouched", ("a",)), "[redacted]")
        self.assertEqual(evidence.scrub_text("x abc y", "abc"), "x [redacted] y")
        self.assertEqual(evidence.scrub_text("ordinary stdout", ()), "ordinary stdout")

    def test_export_allowlist_recursive_redaction_and_raw_rotation_exclusion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, destination = root / "source", root / "export"
            dut = source / "fone01"
            dut.mkdir(parents=True)
            secret = "multiline\npassword"
            (dut / "session.json").write_text(json.dumps({
                "lease": "lease-123", "nested": [{"PASSWORD": "hidden-key-value", "api_token": "t",
                    "secret_info": {"value": "x"}, "message": "uses " + secret}],
                "notice": "Default credentials: user / not-supplied-secret"}))
            (dut / "events.jsonl").write_text(json.dumps({"event": "prepared", "value": secret}) + "\n"
                                               + json.dumps({"event": "ok", "count": 2}) + "\n")
            omitted = ["cpu-console.tx.bin", "cpu-console.tx.bin.1", "cpu-console.rx.bin",
                       "mcu-cli.tx.bin", "serial.jsonl", "serial.jsonl.1", "events.jsonl.1", "unknown.json"]
            for name in omitted:
                (dut / name).write_text("RAW-SECRET")
            (dut / "nested").mkdir()
            (dut / "nested" / "session.json").write_text("RAW-SECRET")
            manifest = evidence.export_probe_events(source, destination, (secret,))
            self.assertEqual(manifest, {"files": ["fone01/session.json", "fone01/events.jsonl"],
                                        "omitted_file_count": len(omitted) + 1, "faults": []})
            self.assertEqual(sorted(p.relative_to(destination).as_posix()
                                    for p in destination.rglob("*") if p.is_file()), sorted(manifest["files"]))
            rendered = "\n".join(path.read_text() for path in destination.rglob("*") if path.is_file())
            for hidden in ("RAW-SECRET", "hidden-key-value", "multiline", "not-supplied-secret"):
                self.assertNotIn(hidden, rendered)
            session = json.loads((destination / "fone01/session.json").read_text())
            self.assertEqual(session["nested"][0]["PASSWORD"], "[redacted]")
            self.assertEqual(session["nested"][0]["api_token"], "[redacted]")
            self.assertEqual(session["nested"][0]["secret_info"], "[redacted]")
            self.assertEqual(session["lease"], "lease-123")
            self.assertEqual(json.loads((destination / "fone01/events.jsonl").read_text().splitlines()[1])["count"], 2)

    def test_symlinks_are_not_exported_or_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, destination = root / "source", root / "export"
            dut, external = source / "fone01", root / "outside"
            dut.mkdir(parents=True)
            external.mkdir()
            (external / "session.json").write_text('{"password":"raw"}')
            (dut / "session.json").symlink_to(external / "session.json")
            (source / "linked-dut").symlink_to(external, target_is_directory=True)
            manifest = evidence.export_probe_events(source, destination)
            self.assertEqual(manifest, {"files": [], "omitted_file_count": 2, "faults": []})
            self.assertEqual(list(destination.iterdir()), [])

    def test_invalid_metadata_fails_closed_without_raw_error_or_partial_export(self):
        for malformed in ('{"value":"SENSITIVE', '{"token":"one","token":"two"}',
                          '{"value": NaN}', '{"value": 1e999}', '[{"value":"SENSITIVE"}]'):
            with self.subTest(malformed=malformed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, destination = root / "source", root / "export"
                dut = source / "fone01"
                dut.mkdir(parents=True)
                (dut / "session.json").write_text('{"lease":"valid"}')
                (dut / "events.jsonl").write_text(malformed)
                with self.assertRaises(evidence.EvidenceError) as caught:
                    evidence.export_probe_events(source, destination)
                self.assertNotIn("SENSITIVE", str(caught.exception))
                self.assertFalse(destination.exists())
                self.assertEqual(list(root.glob(".probe-evidence-*")), [])

    def test_faults_are_detected_before_scrubbing_and_return_no_raw_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, destination = root / "source", root / "export"
            dut = source / "fone01"
            dut.mkdir(parents=True)
            records = [
                {"event": "programmer-result", "verified": True},
                {"event": "fault", "channel": "cpu-console", "text": "Kernel panic: known-secret",
                 "password": "key-only-secret", "nested": {"details": "known-secret"}},
                {"event": "device-event", "text": "ordinary fault word is not a detected fault"},
            ]
            (dut / "events.jsonl").write_text("\n".join(json.dumps(row) for row in records) + "\n")
            (dut / "cpu-console.rx.bin").write_text("RAW-PANIC-SECRET")
            manifest = evidence.export_probe_events(source, destination, ("known-secret", "fault"))
            self.assertEqual(len(manifest["faults"]), 1)
            fault = manifest["faults"][0]
            self.assertEqual(fault["source_file"], "fone01/events.jsonl")
            self.assertEqual(fault["event"], "[redacted]")
            self.assertEqual(fault["text"], "Kernel panic: [redacted]")
            self.assertEqual(fault["password"], "[redacted]")
            serialized = json.dumps(manifest) + (destination / "fone01/events.jsonl").read_text()
            for secret in ("known-secret", "key-only-secret", "RAW-PANIC-SECRET"):
                self.assertNotIn(secret, serialized)
            self.assertFalse((destination / "fone01/cpu-console.rx.bin").exists())

    def test_existing_raw_export_is_rejected_not_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, destination = root / "source", root / "export"
            source.mkdir()
            destination.mkdir()
            (destination / "serial.jsonl").write_text("old raw capture")
            with self.assertRaises(evidence.EvidenceError):
                evidence.export_probe_events(source, destination)

    def test_empty_existing_destination_is_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, destination = root / "source", root / "export"
            source.mkdir()
            destination.mkdir()
            self.assertEqual(evidence.export_probe_events(source, destination)["files"], [])


if __name__ == "__main__":
    unittest.main()
