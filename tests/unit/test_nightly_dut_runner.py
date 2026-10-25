"""Host-only checks: fake commands, fake sysfs, no DUT or hardware access."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock


SPEC = importlib.util.spec_from_file_location(
    "nightly_dut_runner", Path(__file__).resolve().parents[2] / "nightly/dut_runner.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)

MEMTESTER_OUTPUT = """memtester version 4.7.1 (64-bit)
got  16MB (16777216 bytes), trying mlock ...locked.
Loop 1/1:
  Stuck Address       : ok
  Random Value        : ok
  Compare XOR         : ok
  Compare SUB         : ok
  Compare MUL         : ok
  Compare DIV         : ok
  Compare OR          : ok
  Compare AND         : ok
  Sequential Increment: ok
  Solid Bits          : testing 0\b\b\b\b\b\b\b\b\bok
  Block Sequential    : ok
  Checkerboard        : ok
  Bit Spread          : ok
  Bit Flip            : ok
  Walking Ones        : ok
  Walking Zeroes      : ok
  8-bit Writes        : ok
  16-bit Writes       : ok

Done.
"""


class DutRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_command_failure_and_missing_dependency_are_not_passes(self):
        with self.assertRaisesRegex(runner.StageFailure, "exited 4"):
            runner.run_command([sys.executable, "-c", "raise SystemExit(4)"], 3, self.root / "skip.log")
        with self.assertRaises(runner.StageFailure) as caught:
            runner.run_command(["fo-nightly-does-not-exist"], 3, self.root / "missing.log")
        self.assertEqual(caught.exception.status, "missing_dependency")

    def test_timeout_kills_a_process_which_ignores_term(self):
        program = "import os,signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print(os.getpid(),flush=True); time.sleep(30)"
        log = self.root / "timeout.log"
        started = time.monotonic()
        with self.assertRaises(runner.StageFailure) as caught:
            runner.run_command([sys.executable, "-u", "-c", program], .3, log)
        self.assertEqual(caught.exception.status, "timeout")
        self.assertLess(time.monotonic() - started, 5)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(log.read_text().strip()), 0)

    def test_successful_leader_does_not_leave_its_descendant_running(self):
        heartbeat = self.root / "heartbeat"
        child = ("import signal,time; from pathlib import Path; "
                 "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
                 f"p=Path({str(heartbeat)!r}); "
                 "\nwhile True:\n with p.open('a') as f: f.write('x')\n time.sleep(.02)\n")
        parent = ("import subprocess,sys,time; "
                  f"subprocess.Popen([sys.executable,'-c',{child!r}]); time.sleep(.2)")
        runner.run_command([sys.executable, "-c", parent], 4, self.root / "parent.log")
        before = heartbeat.stat().st_size
        time.sleep(.15)
        self.assertEqual(heartbeat.stat().st_size, before)

    def test_dmesg_only_new_lines_and_ring_buffer_loss(self):
        old = "[1] old BUG: already present\n[2] ready"
        new = old + "\n[3] ordinary device warning"
        delta = runner.new_dmesg_lines(old, new)
        self.assertEqual(delta, "[3] ordinary device warning")
        self.assertEqual(runner.kernel_events(delta), [])
        with self.assertRaisesRegex(runner.StageFailure, "continuity lost"):
            runner.new_dmesg_lines(old, "[50] different boot or log wrapped")

    def test_baseline_and_final_use_compatible_raw_dmesg_options(self):
        proc = self.root / "proc"
        proc.mkdir()
        for name in ("meminfo", "cpuinfo", "mounts", "cmdline", "uptime"):
            (proc / name).write_text("test snapshot")
        sysfs = self.root / "sys"
        zone = sysfs / "class/thermal/thermal_zone0"
        zone.mkdir(parents=True)
        (zone / "temp").write_text("42000")
        (zone / "type").write_text("soc")
        calls = []
        def checked_dmesg(argv, timeout, logfile):
            calls.append(argv)
            self.assertEqual(argv[0], "dmesg")
            self.assertIn("--raw", argv)
            self.assertFalse(any(arg == "--color" or arg.startswith("--color=") for arg in argv),
                             "util-linux rejects --raw together with --color")
            Path(logfile).write_text("[1.0] boot completed\n")
        args = SimpleNamespace(output=self.root, replace=False, max_temp_mc=None, expected_boot_id=None)
        with mock.patch.object(runner, "PROC", proc), mock.patch.object(runner, "SYS", sysfs), \
                mock.patch.object(runner, "boot_id", return_value="boot"), \
                mock.patch.object(runner, "run_command", side_effect=checked_dmesg):
            baseline = runner.baseline(args)
            runner.write_json(self.root / "baseline.json", {"status": "pass", **baseline})
            result = runner.final_check(args)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["new_kernel_events"], [])

    def test_initial_fatal_kernel_event_cannot_pass_and_keeps_evidence(self):
        proc = self.root / "proc"
        proc.mkdir()
        for name in ("meminfo", "cpuinfo", "mounts", "cmdline", "uptime"):
            (proc / name).write_text("test snapshot")
        faults = ("Kernel panic - not syncing: fatal exception",
                  "scheduling while atomic: swapper/0/0/0x00000002")
        for index, fault in enumerate(faults):
            with self.subTest(fault=fault):
                output = self.root / f"fatal-{index}"
                def fatal_dmesg(argv, timeout, logfile):
                    Path(logfile).write_text(f"[0.1] {fault}\n")
                with mock.patch.object(runner, "PROC", proc), \
                        mock.patch.object(runner, "SYS", self.root / "missing-sys"), \
                        mock.patch.object(runner, "boot_id", return_value="candidate-boot"), \
                        mock.patch.object(runner, "run_command", side_effect=fatal_dmesg), \
                        contextlib.redirect_stdout(io.StringIO()):
                    code = runner.main(["--output", str(output), "baseline"])
                self.assertEqual(code, 1)
                result = json.loads((output / "baseline.json").read_text())
                self.assertEqual(result["status"], "error")
                self.assertIn("Baseline contains", result["error"])
                sysinfo = json.loads((output / "baseline-sysinfo.json").read_text())
                events = json.loads((output / "baseline-kernel-events.json").read_text())
                self.assertEqual(events, sysinfo["existing_kernel_events"])
                self.assertTrue(events)
                self.assertIn(fault, (output / "baseline-dmesg.log").read_text())

    def test_fault_patterns_are_specific(self):
        benign = "driver: optional firmware failed\nusb: error -2, optional device\nrandom: warning"
        self.assertEqual(runner.kernel_events(benign), [])
        text = "Kernel panic - not syncing\nOut of memory: Killed process 20\nBTRFS error (device sda4): checksum mismatch\nNETDEV WATCHDOG: eth0"
        self.assertEqual({event["kind"] for event in runner.kernel_events(text)},
                         {"panic", "oom", "storage_io", "network_watchdog"})

    def test_hot_sample_is_saved_before_monitor_aborts(self):
        sysfs = self.root / "sys"
        zone = sysfs / "class/thermal/thermal_zone0"
        zone.mkdir(parents=True)
        (zone / "temp").write_text("98000")
        (zone / "type").write_text("soc")
        with mock.patch.object(runner, "SYS", sysfs), mock.patch.object(runner, "boot_id", return_value="boot"):
            monitor = runner.Monitor(self.root, "cpu", "boot", max_temp_mc=95000)
            with self.assertRaisesRegex(runner.StageFailure, "Thermal limit"):
                monitor.sample()
        csv = (self.root / "telemetry.csv").read_text()
        self.assertIn("98000", csv)
        self.assertIn("+00:00", csv)

    def test_monitor_rejects_changed_boot_id(self):
        with mock.patch.object(runner, "boot_id", return_value="unexpected"):
            with self.assertRaisesRegex(runner.StageFailure, "boot_id changed"):
                runner.Monitor(self.root, "memory", "expected").sample()

    def test_network_counters_preserve_missing_values_and_report_real_deltas(self):
        sysfs = self.root / "sys"
        statistics = sysfs / "class/net/end0/statistics"
        statistics.mkdir(parents=True)
        (statistics / "rx_bytes").write_text("150")
        (statistics / "rx_errors").write_text("2")
        (statistics / "tx_dropped").write_text("1")
        with mock.patch.object(runner, "SYS", sysfs):
            current = runner.network_counters()
        self.assertEqual(current["end0"]["rx_bytes"], 150)
        self.assertIsNone(current["end0"]["tx_packets"])
        previous = {"end0": {"rx_bytes": 100, "rx_errors": 2, "tx_dropped": 5}}
        report = runner.network_counter_report(previous, current, same_boot=True)
        self.assertEqual(report["delta"]["end0"]["rx_bytes"], 50)
        self.assertEqual(report["delta"]["end0"]["rx_errors"], 0)
        self.assertIsNone(report["delta"]["end0"]["tx_dropped"])
        self.assertEqual(report["reset_counters"], ["end0:tx_dropped"])

    def test_network_counters_are_not_subtracted_across_planned_reboot(self):
        previous = {"end0": {"rx_bytes": 9000, "rx_errors": 2}}
        current = {"end0": {"rx_bytes": 100, "rx_errors": 0}}
        report = runner.network_counter_report(previous, current, same_boot=False)
        self.assertEqual(report["snapshot"], current)
        self.assertIsNone(report["delta"])
        self.assertEqual(report["scope"], "whole_expected_boot")
        self.assertEqual(report["reset_counters"], [])

    def test_usb_inventory_records_missing_optional_fields_without_failure(self):
        sysfs = self.root / "sys"
        device = sysfs / "bus/usb/devices/1-2"
        device.mkdir(parents=True)
        (device / "idVendor").write_text("37c1")
        (device / "idProduct").write_text("f131")
        (device / "busnum").write_text("1")
        (device.parent / "1-2:1.0").mkdir()
        with mock.patch.object(runner, "SYS", sysfs):
            inventory = runner.usb_inventory()
        self.assertTrue(inventory["available"])
        self.assertEqual(len(inventory["devices"]), 1)
        self.assertEqual(inventory["devices"][0]["sysfs_name"], "1-2")
        self.assertEqual(inventory["devices"][0]["idVendor"], "37c1")
        self.assertIsNone(inventory["devices"][0]["product"])
        with mock.patch.object(runner, "SYS", self.root / "missing-sys"):
            self.assertEqual(runner.usb_inventory(), {"available": False, "devices": []})

    def test_active_child_is_stopped_on_thermal_or_boot_monitor_failure(self):
        for index, reason in enumerate(("Thermal limit reached", "DUT boot_id changed during the stage")):
            with self.subTest(reason=reason):
                monitor = SimpleNamespace(error=None)
                log = self.root / f"monitor-{index}.log"
                def fail_after_child_starts():
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        if log.exists() and log.read_text().strip():
                            monitor.error = reason
                            return
                        time.sleep(.01)
                watcher = threading.Thread(target=fail_after_child_starts)
                watcher.start()
                program = "import os,time; print(os.getpid(),flush=True); time.sleep(30)"
                try:
                    with self.assertRaisesRegex(runner.StageFailure, reason):
                        runner.run_command([sys.executable, "-u", "-c", program], 5, log, monitor)
                finally:
                    watcher.join(timeout=4)
                self.assertFalse(watcher.is_alive())
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(log.read_text().strip()), 0)

    def test_cleanup_reaps_darwin_zombie_before_retrying_group_signal(self):
        for at_probe in (False, True):
            with self.subTest(at_probe=at_probe):
                process = mock.Mock(pid=12345)
                process.poll.return_value = 0
                signals = ([None] if at_probe else []) + [PermissionError('zombie'), ProcessLookupError()]
                if at_probe:
                    signals.append(ProcessLookupError())
                with mock.patch.object(runner.sys, 'platform', 'darwin'), \
                        mock.patch.object(runner.os, 'killpg', side_effect=signals):
                    runner.terminate_group(process)
                self.assertEqual(process.wait.call_args_list,
                                 [mock.call(timeout=0.1), mock.call(timeout=2)])

    def test_cleanup_does_not_hide_a_real_group_permission_error(self):
        for platform, exited in (('darwin', None), ('darwin', 0), ('linux', 0)):
            with self.subTest(platform=platform, exited=exited):
                process = mock.Mock(pid=12345)
                process.poll.return_value = exited
                if exited is None:
                    process.wait.side_effect = subprocess.TimeoutExpired('child', 0.1)
                with mock.patch.object(runner.sys, 'platform', platform), \
                        mock.patch.object(runner.os, 'killpg', side_effect=PermissionError('denied')):
                    with self.assertRaises(PermissionError):
                        runner.terminate_group(process)

    def test_workload_never_starts_after_unintended_reboot(self):
        runner.write_json(self.root / "baseline.json", {"status": "pass", "boot_id": "old"})
        with mock.patch.object(runner, "boot_id", return_value="new"), \
                mock.patch.object(runner, "workload") as workload, \
                contextlib.redirect_stdout(io.StringIO()):
            code = runner.main(["--output", str(self.root), "memory"])
        self.assertEqual(code, 1)
        workload.assert_not_called()
        result = json.loads((self.root / "memory.json").read_text())
        self.assertIn("boot_id changed", result["telemetry"]["error"])
        self.assertEqual(result["status"], "error")
        self.assertIn("boot_id changed", result["error"])

    def test_fio_requires_complete_write_and_verify(self):
        path = self.root / "fio.json"
        path.write_text(json.dumps({"jobs": [{"error": 0, "write": {"io_bytes": 1024}, "read": {"io_bytes": 512}}]}))
        with self.assertRaisesRegex(runner.StageFailure, "incomplete"):
            runner.validate_fio_result(path, 1024)
        path.write_text(json.dumps({"jobs": [{"error": 0, "write": {"io_bytes": 1024}, "read": {"io_bytes": 1024}}]}))
        self.assertEqual(runner.validate_fio_result(path, 1024)["verified_bytes"], 1024)
        path.write_text(json.dumps({"jobs": [{"error": 84}]}))
        with self.assertRaisesRegex(runner.StageFailure, "error 84"):
            runner.validate_fio_result(path, 1024)

    def test_memtester_requires_complete_unmasked_pass_and_allocation(self):
        path = self.root / "memory.log"
        path.write_text(MEMTESTER_OUTPUT)
        result = runner.validate_memtester_result(path, 16 * 1024 * 1024)
        self.assertEqual(len(result["checks"]), 18)
        for partial in (
            MEMTESTER_OUTPUT.replace("Done.", ""),
            MEMTESTER_OUTPUT.replace("Loop 1/1:", "Loop 1/2:"),
            MEMTESTER_OUTPUT.replace("  Random Value        : ok\n", ""),
            MEMTESTER_OUTPUT.replace("  Random Value        : ok", "  Random Value        : FAILURE"),
            MEMTESTER_OUTPUT.replace("16777216 bytes", "8388608 bytes"),
        ):
            with self.subTest(partial=partial):
                path.write_text(partial)
                with self.assertRaises(runner.StageFailure):
                    runner.validate_memtester_result(path, 16 * 1024 * 1024)

    def test_memory_peak_and_full_integrity_share_one_minute_budget(self):
        args = runner.parse_args(["--output", str(self.root), "memory"])
        calls = []
        def command(argv, timeout, logfile, monitor, **kwargs):
            calls.append((argv, timeout, kwargs))
            Path(logfile).write_text(MEMTESTER_OUTPUT if argv[0] == "memtester" else "vm metrics")
            return {"argv": argv, "returncode": 0}
        with mock.patch.object(runner, "run_command", side_effect=command), \
                mock.patch.object(runner.time, "monotonic", side_effect=[100, 145, 153]), \
                mock.patch.dict(runner.os.environ, {"MEMTESTER_TEST_MASK": "1"}):
            result = runner.workload(args, None)
        self.assertEqual(calls[0][0], ["stress-ng", "--vm", "2", "--vm-bytes", "512M",
                                      "--vm-keep", "--vm-method", "all", "--verify", "--abort",
                                      "--timeout", "45s", "--metrics-brief"])
        self.assertEqual(calls[1][0], ["memtester", "16M", "1"])
        self.assertEqual(calls[1][1], 15)
        self.assertNotIn("MEMTESTER_TEST_MASK", calls[1][2]["env"])
        self.assertEqual(result["budget_seconds"], 60)
        self.assertEqual(len(result["integrity"]["checks"]), 18)
        self.assertEqual(result["vm_stress"]["returncode"], 0)

    def test_memory_timeout_and_incomplete_zero_exit_are_failures(self):
        args = runner.parse_args(["--output", str(self.root), "memory"])
        for failure in ("timeout", "partial"):
            with self.subTest(failure=failure):
                def command(argv, timeout, logfile, monitor, **kwargs):
                    if argv[0] == "memtester":
                        Path(logfile).write_text(MEMTESTER_OUTPUT.replace("Done.", ""))
                        if failure == "timeout":
                            raise runner.StageFailure("memtester exceeded deadline", "timeout")
                    return {"returncode": 0}
                with mock.patch.object(runner, "run_command", side_effect=command), \
                        mock.patch.object(runner.time, "monotonic", side_effect=[100, 145]):
                    with self.assertRaises(runner.StageFailure):
                        runner.workload(args, None)

    def test_storage_completes_verification_within_cap_without_time_based_cutoff(self):
        args = runner.parse_args(["--output", str(self.root), "storage"])
        paths = []
        def command(argv, timeout, logfile, monitor, **kwargs):
            self.assertEqual(timeout, 60)
            self.assertFalse(any(arg.startswith(("--time_based", "--runtime")) for arg in argv))
            self.assertIn("--size=134217728", argv)
            self.assertIn("--do_verify=1", argv)
            path = Path(next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--filename=")))
            paths.append(path)
            path.write_bytes(b"fake data")
            runner.write_json(self.root / "storage-fio.json", {"jobs": [{"error": 0,
                "write": {"io_bytes": 134217728}, "read": {"io_bytes": 134217728}}]})
            return {"returncode": 0}
        with mock.patch.object(runner, "verify_ufs_storage", return_value={"root": str(self.root)}), \
                mock.patch.object(runner, "run_command", side_effect=command):
            result = runner.workload(args, None)
        self.assertEqual(result["verification"]["verified_bytes"], 134217728)
        self.assertFalse(paths[0].parent.exists())

    def test_storage_rejects_overlay_and_non_ufs(self):
        with mock.patch.object(runner, "command_json", return_value={"filesystems": [{"fstype": "overlay"}]}):
            with self.assertRaisesRegex(runner.StageFailure, "Unsupported storage"):
                runner.verify_ufs_storage(self.root, self.root)
        values = [
            {"filesystems": [{"fstype": "ext4", "source": "/dev/sda1", "target": "/"}]},
            {"blockdevices": [{"name": "/dev/sda1", "type": "part", "children": [
                {"name": "/dev/sda", "type": "disk", "tran": "sata"}]}]},
        ]
        original_stat = os.stat
        with mock.patch.object(runner, "command_json", side_effect=values), \
                mock.patch.object(runner.stat, "S_ISBLK", return_value=True), \
                mock.patch.object(runner.os, "stat", wraps=os.stat) as mocked_stat, \
                mock.patch.object(runner, "is_ufs_driver", return_value=False):
            mocked_stat.side_effect = lambda path, *a, **k: SimpleNamespace(st_mode=0) if str(path) == "/dev/sda1" else original_stat(path, *a, **k)
            with self.assertRaisesRegex(runner.StageFailure, "not verified UFS"):
                runner.verify_ufs_storage(self.root, self.root)

    def test_ufs_is_detected_from_driver_ancestry(self):
        sysfs = self.root / "sys"
        controller = sysfs / "devices/platform/ufs-controller"
        scsi_device = controller / "host0/target0/0:0:0:0"
        scsi_device.mkdir(parents=True)
        driver = sysfs / "bus/platform/drivers/ufshcd-rockchip"
        driver.mkdir(parents=True)
        (controller / "driver").symlink_to(driver)
        block = sysfs / "class/block/sda"
        block.mkdir(parents=True)
        (block / "device").symlink_to(scsi_device)
        with mock.patch.object(runner, "SYS", sysfs):
            self.assertTrue(runner.is_ufs_driver("sda"))
            self.assertFalse(runner.is_ufs_driver("missing"))

    def test_btrfs_checks_every_backing_device(self):
        uuid = "11111111-1111-1111-1111-111111111111"
        sysfs = self.root / "sys"
        devices = sysfs / "fs/btrfs" / uuid / "devices"
        devices.mkdir(parents=True)
        for name in ("sda4", "sdb1"):
            target = sysfs / "class/block" / name
            target.mkdir(parents=True)
            (devices / name).symlink_to(target)
        values = [
            {"filesystems": [{"fstype": "btrfs", "source": "/dev/sda4[/root]", "uuid": uuid}]},
            {"blockdevices": [{"name": "/dev/sda", "type": "disk", "tran": "ufs"}]},
            {"blockdevices": [{"name": "/dev/sdb", "type": "disk", "tran": "usb"}]},
        ]
        original_stat = os.stat
        def fake_stat(path, *args, **kwargs):
            if str(path) in {"/dev/sda4", "/dev/sdb1"}:
                return SimpleNamespace(st_mode=0)
            return original_stat(path, *args, **kwargs)
        with mock.patch.object(runner, "SYS", sysfs), \
                mock.patch.object(runner, "command_json", side_effect=values), \
                mock.patch.object(runner.stat, "S_ISBLK", return_value=True), \
                mock.patch.object(runner.os, "stat", side_effect=fake_stat), \
                mock.patch.object(runner, "is_ufs_driver", return_value=False):
            with self.assertRaisesRegex(runner.StageFailure, "not verified UFS"):
                runner.verify_ufs_storage(self.root, self.root)

    def test_network_server_rejects_json_error_even_with_zero_exit(self):
        args = SimpleNamespace(stage="network-server", output=self.root, bind="192.0.2.10", port=5201, timeout=90)
        def command(argv, timeout, logfile, monitor):
            Path(logfile).write_text(json.dumps({"error": "connection interrupted"}))
            return {"returncode": 0}
        with mock.patch.object(runner, "run_command", side_effect=command):
            with self.assertRaisesRegex(runner.StageFailure, "iperf3 server error"):
                runner.workload(args, None)

    def test_selftest_cannot_pass_by_skipping_every_case(self):
        for relative in runner.SELFTESTS:
            binary = self.root / relative
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_text("placeholder")
            binary.chmod(0o700)
        args = SimpleNamespace(stage="selftests", output=self.root, selftest_dir=self.root, timeout=5)
        def command(argv, timeout, logfile, monitor, **kwargs):
            Path(logfile).write_text("TAP version 13\n1..1\nok 1 feature # SKIP absent\n")
            return {"returncode": 0}
        with mock.patch.object(runner, "run_command", side_effect=command):
            with self.assertRaisesRegex(runner.StageFailure, "all skipped"):
                runner.workload(args, None)

    def test_storage_uses_own_file_and_cleans_it_after_failure(self):
        args = SimpleNamespace(stage="storage", output=self.root, storage_root=self.root,
                               size_mib=1, timeout=5)
        seen = []
        def failed_command(argv, *unused, **kwargs):
            path = Path(next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--filename=")))
            seen.append(path)
            path.write_bytes(b"partial")
            raise runner.StageFailure("fake fio failure")
        with mock.patch.object(runner, "verify_ufs_storage", return_value={"root": str(self.root)}), \
                mock.patch.object(runner, "run_command", side_effect=failed_command):
            with self.assertRaisesRegex(runner.StageFailure, "fake fio failure"):
                runner.workload(args, None)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].parent.name.startswith("fo-nightly-fio-"))
        self.assertFalse(seen[0].parent.exists())

    def test_failed_baseline_attempt_preserves_successful_baseline(self):
        original = {"status": "pass", "boot_id": "old"}
        runner.write_json(self.root / "baseline.json", original)
        with mock.patch.object(runner, "baseline", side_effect=runner.StageFailure("already exists")), \
                contextlib.redirect_stdout(io.StringIO()):
            code = runner.main(["--output", str(self.root), "baseline"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads((self.root / "baseline.json").read_text()), original)
        self.assertEqual(json.loads((self.root / "baseline-attempt.json").read_text())["status"], "error")

    def test_planned_reboot_checks_early_boot_errors(self):
        runner.write_json(self.root / "baseline.json", {"status": "pass", "boot_id": "old"})
        (self.root / "baseline-dmesg.log").write_text("old successful boot")
        args = SimpleNamespace(output=self.root, expected_boot_id="new", max_temp_mc=None)
        def dmesg(argv, timeout, logfile):
            Path(logfile).write_text("[0.1] BTRFS error (device sda4): I/O error")
        with mock.patch.object(runner, "boot_id", return_value="new"), \
                mock.patch.object(runner, "run_command", side_effect=dmesg):
            with self.assertRaisesRegex(runner.StageFailure, "new kernel fault"):
                runner.final_check(args)
        events = json.loads((self.root / "kernel-events.json").read_text())
        self.assertEqual(events[0]["kind"], "storage_io")

    def test_unplanned_reboot_never_reads_logs_as_a_pass(self):
        runner.write_json(self.root / "baseline.json", {"status": "pass", "boot_id": "old"})
        args = SimpleNamespace(output=self.root, expected_boot_id=None)
        with mock.patch.object(runner, "boot_id", return_value="new"), \
                mock.patch.object(runner, "run_command") as command:
            with self.assertRaisesRegex(runner.StageFailure, "Unexpected reboot"):
                runner.final_check(args)
            command.assert_not_called()

    def test_resource_limits_are_enforced_at_cli(self):
        invalid = [
            ["cpu", "--seconds", "121"],
            ["memory", "--memory", "8G"],
            ["memory", "--timeout", "61"],
            ["memory", "--iterations", "2"],
            ["storage", "--size-mib", "129"],
            ["storage", "--timeout", "61"],
            ["network-server", "--bind", "127.0.0.1", "--port", "65536"],
            ["network-server", "--bind", "127.0.0.1", "--timeout", "181"],
            ["network-server", "--bind", "127.0.0.1", "--timeout", "0"],
        ]
        for args in invalid:
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    runner.parse_args(["--output", str(self.root), *args])

    def test_network_server_accepts_160_seconds_for_120_second_client(self):
        args = runner.parse_args(["--output", str(self.root), "network-server",
                                  "--bind", "192.0.2.10", "--timeout", "160"])
        self.assertEqual(args.timeout, 160)


if __name__ == "__main__":
    unittest.main()
