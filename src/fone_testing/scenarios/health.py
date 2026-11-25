#!/usr/bin/env python3
"""The kernel health stages: ``baseline``, the gate every load stage reads, and ``final-check``.

``health.py baseline|final-check`` reads its request from stdin, refuses it whole when it
breaks a rule (nothing written), and otherwise runs the stage on the shared stage services
of ``_watchdog``. Each stage takes exactly one telemetry sample under its own label; there
is no monitor thread and no ``telemetry`` key.
"""
import os
from pathlib import Path
import re
import shutil
import sys
import time
from types import SimpleNamespace

import _watchdog


MAX_REQUEST_BYTES = 4096
# The keys each action accepts. ``replace`` is the runner's re-baseline option (the host never
# sends it); ``max_temp_mc`` its thermal limit, absent from every host request today.
REQUEST_KEYS = {"baseline": {"output", "replace", "max_temp_mc"},
                "final-check": {"output", "expected_boot_id", "max_temp_mc"}}
MAX_BOOT_ID_CHARACTERS = 128
NETWORK_COUNTERS = tuple(f"{direction}_{counter}" for direction in ("rx", "tx")
                         for counter in ("bytes", "packets", "errors", "dropped"))
# Explicit kernel fault signatures; ordinary words such as error/failed/warning
# are deliberately not a blanket failure rule.
KERNEL_EVENTS = (
    ("panic", re.compile(r"\bKernel panic\b", re.I)),
    ("oops", re.compile(r"\b(?:Oops:|Internal error: Oops|BUG:|Unable to handle kernel (?:paging request|NULL pointer))", re.I)),
    ("atomic_context", re.compile(r"\b(?:scheduling while atomic|sleeping function called from invalid context)\b", re.I)),
    ("oom", re.compile(r"\b(?:Out of memory:|oom-kill:|Memory cgroup out of memory:|Killed process \d+ .*total-vm:)", re.I)),
    ("lockup", re.compile(r"\b(?:watchdog: BUG: soft lockup|watchdog: Watchdog detected hard LOCKUP|rcu: .*stall)", re.I)),
    ("storage_io", re.compile(r"\b(?:I/O error, dev |Buffer I/O error on dev |blk_update_request: I/O error|BTRFS (?:error|critical)|EXT4-fs error)", re.I)),
    ("ufs", re.compile(r"\b(?:ufshcd|ufs(?:hci)?)[^\n]*(?:fatal error|device reset failed|host reset failed|UIC error|command timed out)", re.I)),
    ("network_watchdog", re.compile(r"\bNETDEV WATCHDOG\b", re.I)),
    ("usb_host", re.compile(r"\bxhci[^\n]*(?:host controller not responding|HC died|host controller died)", re.I)),
)


def network_counters():
    """Read counters without resetting them or imposing link-quality thresholds."""
    interfaces = {}
    for interface in sorted((_watchdog.SYS / "class/net").glob("*")):
        values = {}
        for counter in NETWORK_COUNTERS:
            try:
                values[counter] = int(_watchdog.read_text(interface / "statistics" / counter))
            except (OSError, ValueError):
                values[counter] = None
        interfaces[interface.name] = values
    return interfaces


def network_counter_report(before, after, same_boot):
    report = {"snapshot": after, "delta": None, "reset_counters": [],
              "scope": "since_baseline" if same_boot else "whole_expected_boot"}
    if not same_boot:
        return report
    report["delta"] = {}
    report["appeared_interfaces"] = sorted(set(after) - set(before))
    report["disappeared_interfaces"] = sorted(set(before) - set(after))
    for interface in sorted(set(before) | set(after)):
        values = {}
        for counter in NETWORK_COUNTERS:
            old = before.get(interface, {}).get(counter)
            new = after.get(interface, {}).get(counter)
            values[counter] = None
            if isinstance(old, int) and isinstance(new, int):
                if new >= old:
                    values[counter] = new - old
                else:
                    report["reset_counters"].append(f"{interface}:{counter}")
        report["delta"][interface] = values
    return report


def usb_inventory():
    """Enumerate sysfs USB devices, recording absent optional attributes."""
    directory = _watchdog.SYS / "bus/usb/devices"
    devices = []
    for device in sorted(directory.glob("*")):
        # Interfaces such as 1-1:1.0 have no vendor/product IDs; retain the
        # parent USB device and root hubs, not duplicate interface records.
        if ":" in device.name:
            continue
        item = {"sysfs_name": device.name}
        for field in ("idVendor", "idProduct", "product", "busnum", "devnum", "speed"):
            try:
                item[field] = _watchdog.read_text(device / field)
            except OSError:
                item[field] = None
        devices.append(item)
    return {"available": directory.is_dir(), "devices": devices}


def kernel_events(text):
    return [{"kind": kind, "line": line}
            for line in text.splitlines() for kind, pattern in KERNEL_EVENTS
            if pattern.search(line)]


def new_dmesg_lines(before, after):
    """Require a complete baseline suffix; lost continuity must not pass silently."""
    previous = before.splitlines()
    current = after.splitlines()
    if not previous:
        return after
    anchor = previous[-min(32, len(previous)):]
    for index in range(len(current) - len(anchor), -1, -1):
        if current[index:index + len(anchor)] == anchor:
            return "\n".join(current[index + len(anchor):])
    raise _watchdog.StageFailure("Kernel log continuity lost: baseline suffix is no longer in dmesg")


def baseline(args):
    output = args.output
    saved = output / "baseline.json"
    if saved.exists():
        if not args.replace:
            raise _watchdog.StageFailure("Baseline already exists; use baseline --replace after an intentional reboot")
        history = output / "history" / str(time.time_ns())
        history.mkdir(parents=True)
        for name in ("baseline.json", "baseline-dmesg.log", "baseline-sysinfo.json", "baseline-kernel-events.json"):
            if (output / name).exists():
                shutil.copy2(output / name, history / name)
    identity = _watchdog.boot_id()
    pending_log = output / "baseline-dmesg.pending.log"
    _watchdog.run_command(["dmesg", "--raw", "--time-format=raw"], 15, pending_log)
    info = {"boot_id": identity, "captured_at": _watchdog.timestamp(), "uname": list(os.uname()),
            "network_counters": network_counters(), "usb_inventory": usb_inventory()}
    for name in ("meminfo", "cpuinfo", "mounts", "cmdline", "uptime"):
        (output / f"baseline-{name}.log").write_text(_watchdog.read_text(_watchdog.PROC / name) + "\n")
    for name, path in (("os_release", Path("/etc/os-release")),
                       ("device_tree_model", _watchdog.SYS / "firmware/devicetree/base/model")):
        info[name] = _watchdog.read_text(path).replace("\x00", " ") if path.exists() else None
    info["existing_kernel_events"] = kernel_events(_watchdog.read_text(pending_log))
    _watchdog.write_json(output / "baseline-kernel-events.json", info["existing_kernel_events"])
    # The baseline is captured immediately after installing the candidate.
    # A fault during that boot invalidates the candidate even if userspace
    # recovered enough to run this collector. Keep the evidence before failing.
    if info["existing_kernel_events"]:
        _watchdog.write_json(output / "baseline-sysinfo.json", info)
        pending_log.replace(output / "baseline-dmesg.log")
        raise _watchdog.StageFailure(f"Baseline contains {len(info['existing_kernel_events'])} kernel fault "
                                     "signatures; see baseline-kernel-events.json")
    monitor = _watchdog.Monitor(output, "baseline", identity, args.max_temp_mc)
    monitor.sample()
    info["temperature_max_mc"] = monitor.maximum_mc
    _watchdog.write_json(output / "baseline-sysinfo.json", info)
    pending_log.replace(output / "baseline-dmesg.log")
    return info


def final_check(args):
    base = _watchdog.load_baseline(args.output)
    expected = args.expected_boot_id or base["boot_id"]
    current = _watchdog.boot_id()
    if current != expected:
        raise _watchdog.StageFailure(f"Unexpected reboot: expected {expected}, found {current}")
    log = args.output / "final-dmesg.log"
    _watchdog.run_command(["dmesg", "--raw", "--time-format=raw"], 15, log)
    new_expected_boot = expected != base["boot_id"]
    # The controller explicitly authorizes the new identity after its planned
    # reboot. Inspect that entire boot's log, including early driver failures.
    delta = _watchdog.read_text(log) if new_expected_boot else new_dmesg_lines(
        _watchdog.read_text(args.output / "baseline-dmesg.log"), _watchdog.read_text(log))
    (args.output / "new-dmesg.log").write_text(delta + ("\n" if delta else ""))
    events = kernel_events(delta)
    _watchdog.write_json(args.output / "kernel-events.json", events)
    network = network_counter_report(base.get("network_counters", {}), network_counters(), not new_expected_boot)
    _watchdog.write_json(args.output / "network-counters-final.json", network)
    if events:
        raise _watchdog.StageFailure(f"Found {len(events)} new kernel fault signatures; see kernel-events.json")
    monitor = _watchdog.Monitor(args.output, "final-check", expected, args.max_temp_mc)
    monitor.sample()
    return {"boot_id": current, "new_kernel_events": events, "new_dmesg_lines": len(delta.splitlines()),
            "temperature_max_mc": monitor.maximum_mc,
            "network_counters": network,
            "dmesg_scope": "whole_expected_boot" if new_expected_boot else "since_baseline"}


ACTIONS = ("baseline", "final-check")


def read_request(stage):
    """The stage's options from the host's request on stdin, refused whole when it breaks any rule.

    The request reaches a process running under sudo, so every key and value is checked
    here, as strictly as the runner's options were; a refusal writes nothing.
    """
    request = _watchdog.read_request(MAX_REQUEST_BYTES)
    unknown = set(request) - REQUEST_KEYS[stage]
    if unknown:
        raise _watchdog.Refused(f"{stage} request has unknown keys: {sorted(unknown)}")
    args = SimpleNamespace(**{"replace": False, "expected_boot_id": None, "max_temp_mc": None, **request})
    args.output = _watchdog.output_path(request)
    if not isinstance(args.replace, bool):
        raise _watchdog.Refused("Request replace must be true or false")
    boot = args.expected_boot_id
    if boot is not None and not (isinstance(boot, str) and boot and "\x00" not in boot
                                 and len(boot) <= MAX_BOOT_ID_CHARACTERS):
        raise _watchdog.Refused(f"Request expected_boot_id must be a non-empty string without NUL of at most "
                                f"{MAX_BOOT_ID_CHARACTERS} characters")
    limit = args.max_temp_mc
    if limit is not None and not (isinstance(limit, int) and not isinstance(limit, bool) and limit > 0):
        raise _watchdog.Refused("Request max_temp_mc must be a positive integer or null")
    return args


def run(argv, lease):
    """Stage ``argv`` (``baseline`` or ``final-check``) under the armed lease; its exit code."""
    if len(argv) != 1 or argv[0] not in ACTIONS:
        _watchdog.print_reply({"status": "refused", "error": "usage: health.py baseline|final-check", "lease": lease})
        return 2
    stage = argv[0]
    try:
        args = read_request(stage)
    except _watchdog.StageFailure as exc:
        # Refused, or interrupted while the request was read: nothing written.
        _watchdog.print_reply({"stage": stage, "status": exc.status, "error": str(exc), "lease": lease})
        return 2 if isinstance(exc, _watchdog.Refused) else 1

    def write(result):
        # A failed attempt to capture a new baseline must not destroy the last
        # successful baseline or make its kernel log comparison unavailable.
        path = args.output / "baseline.json"
        if result["status"] != "pass" and path.exists():
            path = args.output / "baseline-attempt.json"
        _watchdog.write_json(path, result)

    def body(_monitor, _directory):
        return baseline(args) if stage == "baseline" else final_check(args)

    # Unmonitored: each body takes its single sample itself (final-check after loading the
    # baseline), and still writes its stage file; only final-check keeps history.
    return _watchdog.run_stage(stage, args.output, body, lease=lease, monitored=False,
                               rotate=stage == "final-check", writes=True,
                               write=write if stage == "baseline" else None)


def main(argv=None):
    """Run ``baseline`` or ``final-check`` with the stop handlers installed and the stdout lease armed."""
    return _watchdog.serve(sys.argv[1:] if argv is None else list(argv), run)


if __name__ == "__main__":
    # The host reads exit 255 as a lost SSH connection: only 0, 1 and 2 leave the stage.
    code = main()
    sys.exit(code if code in (0, 1, 2) else 1)
