#!/usr/bin/env python3
"""Check archived fo-lab status snapshots for a completed baseline restoration.

This command makes no connections. A provision report has no completed lease ID,
so the caller must supply the end-of-job boundary with --not-before.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys


PLACE = "fone01"
PROVISION_STEPS = {"probe-nodes", "probe-cli", "mcu-cli", "cpu", "ssh", "dut-usb", "baseline"}
HEALTH_CHECKS = {"nodes", "probe-cli", "mcu-cli", "cpu", "ssh", "dut-usb", "baseline"}
IDENTITY_KEYS = {
    "mcu": {"rp2350_firmware_commit", "rp2350_firmware_commit_dirty", "rp2350_firmware_target"},
    "linux": {"BUILD_ID", "kernel", "profile"},
}
CORRELATION_LIMITATION = (
    "Status snapshots and provision reports do not identify the completed lease/job. "
    "This check proves baseline identity and temporal ordering against the caller's "
    "--not-before boundary, not attribution to a particular lease."
)


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None
    except ValueError:
        return None


def mapping(value):
    return value if isinstance(value, dict) else {}


def valid_identity(value):
    if not isinstance(value, dict):
        return False
    return all(
        isinstance(value.get(component), dict)
        and keys <= value[component].keys()
        and all(isinstance(v, str) and v for v in value[component].values())
        for component, keys in IDENTITY_KEYS.items()
    )


def baseline(report):
    steps = report.get("steps")
    if not isinstance(steps, list):
        return None
    matches = [step for step in steps if isinstance(step, dict) and step.get("name") == "baseline"]
    if len(matches) != 1 or matches[0].get("ok") is not True:
        return None
    identity = matches[0].get("detail")
    return identity if valid_identity(identity) else None


def verify(before, after, not_before):
    """Return a JSON-serializable, fail-closed audit without performing any I/O."""
    result = {
        "schema": 1, "ok": False, "place": PLACE, "not_before": not_before,
        "checks": [], "correlation": {"kind": "temporal", "lease_id": None,
                                       "limitation": CORRELATION_LIMITATION},
    }

    def check(name, ok, detail):
        result["checks"].append({"name": name, "ok": bool(ok), "detail": detail})

    check("status-objects", isinstance(before, dict) and isinstance(after, dict),
          "Both inputs must be fo-lab status JSON objects")
    before, after = mapping(before), mapping(after)
    old = mapping(mapping(before.get("places")).get(PLACE))
    new = mapping(mapping(after.get("places")).get(PLACE))
    for label, place in (("before", old), ("after", new)):
        tags = place.get("tags")
        check(f"{label}-real-place", place.get("kind") == "probe"
              and isinstance(tags, list) and "real" in tags and "fake" not in tags,
              f"{PLACE} must be a real probe place")
    check("place-free", new.get("state") == "free", {"state": new.get("state")})
    check("place-unleased", "lease" in new and new["lease"] is None,
          {"lease": new.get("lease"), "field_present": "lease" in new})
    check("place-linux", new.get("dut_state") == "linux", {"dut_state": new.get("dut_state")})
    for key, expected_type in (("leases", dict), ("jobs", dict), ("queue", list)):
        value = after.get(key)
        check(f"no-{key}", isinstance(value, expected_type) and len(value) == 0,
              {"count": len(value) if isinstance(value, expected_type) else None})

    previous_report = mapping(old.get("report"))
    report = mapping(new.get("report"))
    expected = baseline(previous_report)
    observed = baseline(report)
    check("before-baseline", previous_report.get("ok") is True and expected is not None,
          "Expected MCU and Linux identity comes from the successful pre-run baseline step")
    result["expected_baseline"] = expected
    check("provision-ok", report.get("ok") is True and report.get("error") is None,
          {"ok": report.get("ok"), "error": report.get("error")})
    steps = report.get("steps")
    names = [s.get("name") for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []
    steps_ok = (isinstance(steps, list) and bool(steps)
                and all(isinstance(s, dict) and isinstance(s.get("name"), str)
                        and s["name"] and s.get("ok") is True for s in steps))
    check("provision-steps", steps_ok and len(names) == len(set(n for n in names if isinstance(n, str)))
          and PROVISION_STEPS <= set(n for n in names if isinstance(n, str)),
          {"required": sorted(PROVISION_STEPS), "observed": names})
    check("provision-baseline", expected is not None and observed == expected,
          {"observed": observed})

    boundary, provision_at = timestamp(not_before), timestamp(report.get("at"))
    check("not-before-timestamp", boundary is not None, "Boundary must be timezone-aware ISO 8601")
    check("provision-after-job", boundary is not None and provision_at is not None
          and provision_at >= boundary, {"report_at": report.get("at"), "not_before": not_before})

    health = mapping(new.get("health"))
    checks = mapping(health.get("checks"))
    check("health-ok", health.get("ok") is True, {"ok": health.get("ok")})
    check("health-checks", HEALTH_CHECKS <= checks.keys()
          and all(isinstance(v, str) and bool(v) and not v.startswith("FAIL") for v in checks.values()),
          {"required": sorted(HEALTH_CHECKS), "observed": sorted(checks)})
    health_at = timestamp(health.get("at"))
    check("health-after-provision", health_at is not None and provision_at is not None
          and health_at >= provision_at,
          {"health_at": health.get("at"), "report_at": report.get("at")})
    health_identity = None
    try:
        health_identity = json.loads(checks.get("baseline", ""))
    except (ValueError, TypeError):
        pass
    check("health-baseline", expected is not None and health_identity == expected,
          {"observed": health_identity})

    old_alerts, new_alerts = before.get("alerts", []), after.get("alerts", [])
    result["advisories"] = {
        "before": old_alerts, "after": new_alerts,
        "new": [a for a in new_alerts if a not in old_alerts]
        if isinstance(old_alerts, list) and isinstance(new_alerts, list) else None,
        "affects_result": False,
    }
    result["ok"] = all(item["ok"] for item in result["checks"])
    result["failed_checks"] = [item["name"] for item in result["checks"] if not item["ok"]]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True, type=Path)
    parser.add_argument("--after", required=True, type=Path)
    parser.add_argument("--not-before", required=True, help="Timezone-aware end-of-job ISO timestamp")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.output.resolve() in {args.before.resolve(), args.after.resolve()}:
        parser.error("--output must not overwrite a status input")
    inputs = {}
    try:
        snapshots = []
        for name, path in (("before", args.before), ("after", args.after)):
            raw = path.read_bytes()
            inputs[name] = {"path": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest()}
            snapshots.append(json.loads(raw))
        result = verify(*snapshots, args.not_before)
    except (OSError, ValueError) as error:
        result = {"schema": 1, "ok": False, "place": PLACE, "not_before": args.not_before,
                  "failed_checks": ["input-read"], "checks": [
                      {"name": "input-read", "ok": False, "detail": str(error)}]}
    result["inputs"] = inputs
    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2) + "\n")
    except OSError as error:
        print(f"Cannot write restore evidence: {error}", file=sys.stderr)
        return 2
    print("Restore evidence: " + ("PASS" if result["ok"] else
          "FAIL (" + ", ".join(result["failed_checks"]) + ")"), file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
