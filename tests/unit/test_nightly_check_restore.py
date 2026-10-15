import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SPEC = importlib.util.spec_from_file_location(
    "nightly_check_restore", Path(__file__).parents[2] / "nightly/check_restore.py")
restore = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(restore)


class RestoreEvidence(unittest.TestCase):
    def setUp(self):
        self.identity = {
            "mcu": {"rp2350_firmware_commit": "93d73772", "rp2350_firmware_commit_dirty": "false",
                    "rp2350_firmware_target": "2"},
            "linux": {"BUILD_ID": "1178", "kernel": "7.3.0-rc2-g28eede17bed1", "profile": "Desktop"},
        }
        steps = [{"name": name, "ok": True, "detail": "ok"}
                 for name in sorted(restore.PROVISION_STEPS - {"baseline"})]
        steps.append({"name": "baseline", "ok": True, "detail": copy.deepcopy(self.identity)})
        self.after = {
            "places": {"fone01": {"state": "free", "lease": None, "kind": "probe", "tags": ["real"],
                                   "dut_state": "linux",
                "report": {"ok": True, "error": None, "at": "2026-10-15T13:00:00Z", "steps": steps},
                "health": {"ok": True, "at": "2026-10-15T13:01:00Z", "checks": {
                    **dict.fromkeys(restore.HEALTH_CHECKS, "ok"), "baseline": json.dumps(self.identity)}}}},
            "leases": {}, "jobs": {}, "queue": [], "alerts": [{"kind": "driver-failed", "driver": "usb-mux"}],
        }
        self.before = copy.deepcopy(self.after)
        self.before["places"]["fone01"]["report"]["at"] = "2026-10-13T10:00:00Z"
        self.boundary = "2026-10-15T12:59:59Z"

    def result(self):
        return restore.verify(self.before, self.after, self.boundary)

    def test_complete_evidence_passes_and_advisory_does_not_fail(self):
        self.after["alerts"].append({"kind": "another-advisory"})
        result = self.result()
        self.assertTrue(result["ok"])
        self.assertEqual(result["failed_checks"], [])
        self.assertEqual(result["advisories"]["new"], [{"kind": "another-advisory"}])
        self.assertFalse(result["advisories"]["affects_result"])
        self.assertIn("not attribution", result["correlation"]["limitation"])

    def test_real_place_free_and_unleased_are_mandatory(self):
        for field, value, failed in [("state", "provisioning", "place-free"),
                                     ("lease", "active", "place-unleased"),
                                     ("kind", "fake", "after-real-place"),
                                     ("tags", ["fake"], "after-real-place"),
                                     ("dut_state", "recovery", "place-linux")]:
            original = copy.deepcopy(self.after)
            self.after["places"]["fone01"][field] = value
            with self.subTest(field=field):
                self.assertIn(failed, self.result()["failed_checks"])
            self.after = original
        del self.after["places"]["fone01"]["lease"]
        self.assertIn("place-unleased", self.result()["failed_checks"])

    def test_active_or_missing_global_work_is_rejected(self):
        for field, active in [("leases", {"l1": ["fone01"]}), ("jobs", {"1": {}}), ("queue", [{}])]:
            for value in [active, None, ""]:
                original = copy.deepcopy(self.after)
                self.after[field] = value
                with self.subTest(field=field, value=value):
                    self.assertIn("no-" + field, self.result()["failed_checks"])
                self.after = original
            del self.after[field]
            self.assertIn("no-" + field, self.result()["failed_checks"])
            self.after[field] = [] if field == "queue" else {}

    def test_stale_provision_cannot_be_rescued_by_fresh_health(self):
        self.after["places"]["fone01"]["report"]["at"] = "2026-10-15T12:59:58Z"
        self.assertIn("provision-after-job", self.result()["failed_checks"])

    def test_health_must_follow_provision(self):
        self.after["places"]["fone01"]["health"]["at"] = "2026-10-15T12:59:59Z"
        self.assertIn("health-after-provision", self.result()["failed_checks"])

    def test_timestamps_are_timezone_aware_and_compared_as_instants(self):
        self.boundary = "2026-10-15T14:00:00+01:00"
        self.assertTrue(self.result()["ok"])
        for value in ["2026-10-15T13:00:00", "not a date", None]:
            self.boundary = value
            self.assertIn("not-before-timestamp", self.result()["failed_checks"])
        self.boundary = "2026-10-15T12:59:59Z"
        for section, failure in [("report", "provision-after-job"), ("health", "health-after-provision")]:
            del self.after["places"]["fone01"][section]["at"]
            self.assertIn(failure, self.result()["failed_checks"])

    def test_report_status_and_every_step_must_pass(self):
        place = self.after["places"]["fone01"]
        place["report"]["ok"] = False
        self.assertIn("provision-ok", self.result()["failed_checks"])
        place["report"]["ok"] = True
        place["report"]["steps"][0]["ok"] = False
        self.assertIn("provision-steps", self.result()["failed_checks"])
        place["report"]["steps"][0]["ok"] = 1
        self.assertIn("provision-steps", self.result()["failed_checks"])

    def test_empty_partial_duplicate_and_malformed_steps_fail(self):
        complete = copy.deepcopy(self.after["places"]["fone01"]["report"]["steps"])
        for steps in [[], complete[:-1], complete + [complete[0]], complete + [None],
                      complete + [{"name": [], "ok": True}], [complete[-1]]]:
            self.after["places"]["fone01"]["report"]["steps"] = steps
            with self.subTest(steps=steps):
                self.assertIn("provision-steps", self.result()["failed_checks"])

    def test_full_baseline_identity_must_match_before(self):
        for component, key in [("linux", "BUILD_ID"), ("linux", "kernel"), ("linux", "profile"),
                               ("mcu", "rp2350_firmware_commit"), ("mcu", "rp2350_firmware_commit_dirty"),
                               ("mcu", "rp2350_firmware_target")]:
            original = copy.deepcopy(self.after)
            self.after["places"]["fone01"]["report"]["steps"][-1]["detail"][component][key] = "wrong"
            with self.subTest(component=component, key=key):
                self.assertIn("provision-baseline", self.result()["failed_checks"])
            self.after = original

    def test_missing_expected_baseline_never_passes(self):
        del self.before["places"]["fone01"]["report"]["steps"][-1]["detail"]["linux"]["BUILD_ID"]
        self.assertIn("before-baseline", self.result()["failed_checks"])
        self.assertIn("provision-baseline", self.result()["failed_checks"])

    def test_health_must_be_successful_complete_and_internally_consistent(self):
        health = self.after["places"]["fone01"]["health"]
        health["ok"] = False
        self.assertIn("health-ok", self.result()["failed_checks"])
        health["ok"] = True
        health["checks"]["ssh"] = "FAIL timeout"
        self.assertIn("health-checks", self.result()["failed_checks"])
        del health["checks"]["ssh"]
        self.assertIn("health-checks", self.result()["failed_checks"])

    def test_health_baseline_is_exact_parsed_json(self):
        health = self.after["places"]["fone01"]["health"]
        health["checks"]["baseline"] = json.dumps(self.identity, indent=4, sort_keys=True)
        self.assertTrue(self.result()["ok"])
        for identity in ["invalid json", self.identity, "null", "{}",
                         json.dumps({**self.identity, "extra": "unexpected"})]:
            health["checks"]["baseline"] = identity
            with self.subTest(identity=identity):
                self.assertIn("health-baseline", self.result()["failed_checks"])

    def test_malformed_status_cannot_pass(self):
        for value in [None, [], {}, {"places": {"fone01": None}}]:
            result = restore.verify(self.before, value, self.boundary)
            self.assertFalse(result["ok"])

    def test_cli_records_exact_input_digests_and_failure_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            before, after, output = [Path(directory) / name for name in ("before.json", "after.json", "audit.json")]
            before.write_text(json.dumps(self.before))
            after.write_text(json.dumps(self.after))
            args = ["--before", str(before), "--after", str(after), "--not-before", self.boundary,
                    "--output", str(output)]
            self.assertEqual(restore.main(args), 0)
            audit = json.loads(output.read_text())
            self.assertEqual(audit["inputs"]["after"]["sha256"], hashlib.sha256(after.read_bytes()).hexdigest())
            self.assertEqual(audit["inputs"]["before"]["path"], str(before.resolve()))
            self.after["leases"] = {"active": ["fone01"]}
            after.write_text(json.dumps(self.after))
            self.assertEqual(restore.main(args), 1)
            self.assertFalse(json.loads(output.read_text())["ok"])
            after.write_text("invalid json")
            self.assertEqual(restore.main(args), 1)
            self.assertEqual(json.loads(output.read_text())["failed_checks"], ["input-read"])


if __name__ == "__main__":
    unittest.main()
