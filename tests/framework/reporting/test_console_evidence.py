import json
from pathlib import Path
import tempfile
import unittest

from fone_testing.reporting.evidence import probe as evidence, redaction


class EvidenceExport(unittest.TestCase):
    def setUp(self):
        self.lease = {"lease": "lease-123", "duts": [
            {"name": "dut0", "place": "fone01", "kind": "probe"}]}
        self.session = {"id": "session-123", "place": "fone01", "phase": "job", "lease": "lease-123",
                        "started": "2026-10-15T11:07:46.946+00:00", "ended": None}
        self.start = {"event": "session-start", "phase": "job", "at": self.session["started"]}

    def metadata(self, dut, events=(), **session_fields):
        dut.mkdir(parents=True, exist_ok=True)
        (dut / "session.json").write_text(json.dumps({**self.session, **session_fields}))
        rows = [self.start, *({"at": self.session["started"], **event} for event in events)]
        (dut / "events.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    def export(self, source, destination, secrets=()):
        return evidence.export_probe_events(source, destination, secrets, lease=self.lease)

    def test_scrub_json_preserves_keys_even_when_password_is_user(self):
        source = {"username": "user", "user_count": 2, "nested": [{"password": "anything",
                  "description": "logged in as user"}], "ok": True}
        result = redaction.scrub_json(source, ("user",))
        self.assertEqual(result, {"username": "[redacted]", "user_count": 2,
            "nested": [{"password": "[redacted]", "description": "logged in as [redacted]"}], "ok": True})
        self.assertEqual(source["username"], "user")

    def test_scrub_multiline_literals_overlaps_and_default_credential_notices(self):
        text = "safe\nprefix first\nsecond suffix\nDefault credentials: user / unknown\nDEFAULT CREDENTIALS are hidden\nend"
        result = redaction.scrub_text(text, ("first\nsecond", "first", "", None))
        self.assertEqual(result, "safe\nprefix [redacted] suffix\n[redacted]\n[redacted]\nend")
        self.assertEqual(redaction.scrub_text("Default credentials: untouched", ("a",)), "[redacted]")
        self.assertEqual(redaction.scrub_text("x abc y", "abc"), "x [redacted] y")
        self.assertEqual(redaction.scrub_text("ordinary stdout", ()), "ordinary stdout")

    def test_export_allowlist_recursive_redaction_and_raw_rotation_exclusion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, destination = root / "source", root / "export"
            dut = source / "fone01"
            secret = "multiline\npassword"
            self.metadata(dut, [{"event": "prepared", "value": secret}, {"event": "ok", "count": 2}],
                nested=[{"PASSWORD": "hidden-key-value", "api_token": "t",
                    "secret_info": {"value": "x"}, "message": "uses " + secret}],
                notice="Default credentials: user / not-supplied-secret")
            omitted = ["cpu-console.tx.bin", "cpu-console.tx.bin.1", "cpu-console.rx.bin",
                       "mcu-cli.tx.bin", "serial.jsonl", "serial.jsonl.1", "unknown.json"]
            for name in omitted:
                (dut / name).write_text("RAW-SECRET")
            (dut / "nested").mkdir()
            (dut / "nested" / "session.json").write_text("RAW-SECRET")
            manifest = self.export(source, destination, (secret,))
            self.assertEqual(manifest, {"files": ["fone01/session.json", "fone01/events.jsonl"],
                                        "omitted_file_count": len(omitted) + 1, "faults": [],
                                        "lease": "lease-123", "sessions": {"fone01": "session-123"}})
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
            self.assertEqual(json.loads((destination / "fone01/events.jsonl").read_text().splitlines()[2])["count"], 2)

    def test_rotated_events_export_one_ordered_scrubbed_stream(self):
        with tempfile.TemporaryDirectory() as directory:
            source, destination = Path(directory) / "source", Path(directory) / "export"
            dut = source / "fone01"
            fault = dict(event="fault", event_id="one", channel="mcu-log", text="crash secret")
            ack = dict(event="mcu-crash-recovered", event_id="one")
            self.metadata(dut, [fault, ack, {"event": "done"}])
            active = dut / "events.jsonl"
            start, crash, recovered, done = active.read_text().splitlines(keepends=True)
            (dut / "events.jsonl.2").write_text(start + crash)
            (dut / "events.jsonl.1").write_text(recovered)
            active.write_text(done)

            manifest = self.export(source, destination, ("secret",))
            output = destination / "fone01"
            self.assertEqual(sorted(p.name for p in output.iterdir()), ["events.jsonl", "session.json"])
            rows = [json.loads(line) for line in (output / "events.jsonl").read_text().splitlines()]
            self.assertEqual([row["event"] for row in rows], ["session-start", "fault", "mcu-crash-recovered", "done"])
            self.assertEqual(rows[1]["text"], "crash [redacted]")
            self.assertEqual(rows[1]["event_id"], rows[2]["event_id"])
            self.assertEqual(manifest["faults"], [dict(rows[1], source_file="fone01/events.jsonl")])

    def test_invalid_archive_aborts_export(self):
        for case in ("gap", "empty", "lost-start", "foreign", "symlink", "partial"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                source, destination = Path(directory) / "source", Path(directory) / "export"
                dut = source / "fone01"
                self.metadata(dut, [{"event": "fault", "session": "other" if case == "foreign" else self.session["id"]}])
                active = dut / "events.jsonl"
                archive = dut / ("events.jsonl.2" if case in ("gap", "empty") else "events.jsonl.1")
                active.replace(archive)
                active.write_text(json.dumps(dict(event="done", at=self.session["started"])) + "\n")
                if case == "empty":
                    (dut / "events.jsonl.1").touch()
                elif case == "lost-start":
                    archive.write_text(active.read_text())
                elif case == "symlink":
                    archive.rename(source / "outside")
                    archive.symlink_to(source / "outside")
                elif case == "partial":
                    archive.write_text(archive.read_text() + '{"event":')
                with self.assertRaises(evidence.EvidenceError):
                    self.export(source, destination)
                self.assertFalse(destination.exists())

    def test_symlinks_are_not_exported_or_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, destination = root / "source", root / "export"
            dut, external = source / "fone01", root / "outside"
            self.metadata(dut)
            external.mkdir()
            (external / "session.json").write_text('{"password":"raw"}')
            (dut / "session.json").unlink()
            (dut / "session.json").symlink_to(external / "session.json")
            (source / "linked-dut").symlink_to(external, target_is_directory=True)
            with self.assertRaises(evidence.EvidenceError):
                self.export(source, destination)
            self.assertFalse(destination.exists())
            (dut / "session.json").unlink()
            self.metadata(dut)
            manifest = self.export(source, destination)
            self.assertEqual(manifest["omitted_file_count"], 1)
            self.assertFalse((destination / "linked-dut").exists())

    def test_invalid_metadata_fails_closed_without_raw_error_or_partial_export(self):
        for malformed in ('{"value":"SENSITIVE', '{"token":"one","token":"two"}',
                          '{"value": NaN}', '{"value": 1e999}', '[{"value":"SENSITIVE"}]'):
            with self.subTest(malformed=malformed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, destination = root / "source", root / "export"
                dut = source / "fone01"
                self.metadata(dut)
                (dut / "events.jsonl").write_text(malformed + "\n")
                with self.assertRaises(evidence.EvidenceError) as caught:
                    self.export(source, destination)
                self.assertNotIn("SENSITIVE", str(caught.exception))
                self.assertFalse(destination.exists())
                self.assertEqual(list(root.glob(".probe-evidence-*")), [])

    def test_faults_are_detected_before_scrubbing_and_return_no_raw_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, destination = root / "source", root / "export"
            dut = source / "fone01"
            records = [
                {"event": "programmer-result", "verified": True},
                {"event": "fault", "channel": "cpu-console", "text": "Kernel panic: known-secret",
                 "password": "key-only-secret", "nested": {"details": "known-secret"}},
                {"event": "device-event", "text": "ordinary fault word is not a detected fault"},
            ]
            self.metadata(dut, records)
            (dut / "cpu-console.rx.bin").write_text("RAW-PANIC-SECRET")
            manifest = self.export(source, destination, ("known-secret", "fault"))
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
                self.export(source, destination)

    def test_empty_existing_destination_is_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, destination = root / "source", root / "export"
            self.metadata(source / "fone01")
            destination.mkdir()
            self.assertEqual(len(self.export(source, destination)["files"]), 2)

    def test_missing_metadata_or_empty_event_history_fails(self):
        for missing in ("directory", "session.json", "events.jsonl", "empty-events"):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as directory:
                source, destination = Path(directory) / "source", Path(directory) / "export"
                source.mkdir()
                if missing != "directory":
                    self.metadata(source / "fone01")
                    if missing == "empty-events":
                        (source / "fone01/events.jsonl").write_text("\n")
                    else:
                        (source / "fone01" / missing).unlink()
                with self.assertRaises(evidence.EvidenceError):
                    self.export(source, destination)
                self.assertFalse(destination.exists())

    def test_session_must_match_lease_and_place(self):
        for field, wrong in (("lease", "other-lease"), ("place", "fone99"), ("phase", "idle"),
                             ("id", ""), ("started", "2026-10-15T11:00:00")):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                source, destination = Path(directory) / "source", Path(directory) / "export"
                self.metadata(source / "fone01", **{field: wrong})
                with self.assertRaises(evidence.EvidenceError):
                    self.export(source, destination)
                self.assertFalse(destination.exists())

    def test_missing_or_foreign_event_history_is_not_fault_free(self):
        event = {"event": "fault", "at": self.session["started"], "lease": self.lease["lease"]}
        for rows in ([event], [{**self.start, "phase": "idle"}], [self.start, self.start],
                     [self.start, {**event, "lease": "other"}],
                     [self.start, {**event, "session": "other"}],
                     [self.start, {**event, "at": "2026-10-15T10:00:00Z"}],
                     [self.start, {"at": self.session["started"]}]):
            with self.subTest(rows=rows), tempfile.TemporaryDirectory() as directory:
                source, destination = Path(directory) / "source", Path(directory) / "export"
                self.metadata(source / "fone01")
                (source / "fone01/events.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")
                with self.assertRaises(evidence.EvidenceError):
                    self.export(source, destination)
                self.assertFalse(destination.exists())

    def test_every_leased_dut_requires_matching_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            source, destination = Path(directory) / "source", Path(directory) / "export"
            self.metadata(source / "fone01")
            self.lease["duts"].append({"name": "dut1", "place": "fone02", "kind": "probe"})
            with self.assertRaises(evidence.EvidenceError):
                self.export(source, destination)
            self.metadata(source / "fone02", place="fone02", id="session-456")
            manifest = self.export(source, destination)
            self.assertEqual(manifest["sessions"], {"fone01": "session-123", "fone02": "session-456"})
            self.assertEqual(len(manifest["files"]), 4)

    def test_oversized_or_excessive_events_abort_without_partial_export(self):
        from unittest.mock import patch
        for limit, value in (('MAX_SESSION_BYTES', 8), ('MAX_EVENT_LINE_BYTES', 8),
                             ('MAX_EVENT_BYTES', 100), ('MAX_EVENTS', 1), ('MAX_FAULTS', 0)):
            with self.subTest(limit=limit), tempfile.TemporaryDirectory() as directory:
                source, destination = Path(directory) / 'source', Path(directory) / 'export'
                self.metadata(source / 'fone01', [{'event': 'fault', 'message': 'observed fault'}])
                active = source / 'fone01/events.jsonl'
                start, fault = active.read_bytes().splitlines(keepends=True)
                active.with_name('events.jsonl.1').write_bytes(start)
                active.write_bytes(fault)
                with patch.object(evidence, limit, value), self.assertRaises(evidence.EvidenceError):
                    self.export(source, destination)
                self.assertFalse(destination.exists())
                self.assertEqual(list(destination.parent.glob('.probe-evidence-*')), [])

    def test_missing_invalid_or_duplicate_lease_identity_is_rejected(self):
        for lease in (None, {}, {"lease": "lease-123", "duts": []},
                      {"lease": "lease-123", "duts": [None]},
                      {"lease": "lease-123", "duts": [{"name": "dut0", "place": "../outside", "kind": "probe"}]},
                      {"lease": "lease-123", "duts": self.lease["duts"] * 2}):
            with self.subTest(lease=lease), self.assertRaises(evidence.EvidenceError):
                evidence.lease_identity(lease)


if __name__ == "__main__":
    unittest.main()
