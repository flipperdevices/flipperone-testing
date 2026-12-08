from tests.product.compute.selftests import SELFTESTS
import contextlib
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from tests.framework.fakes.workload_agent import runner, MEMTESTER_OUTPUT


class DutRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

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

    def test_memory_result_identifies_the_failing_thermal_file(self):
        sysfs = self.root / "sys"
        temperature = sysfs / "class/thermal/thermal_zone0/temp"
        temperature.parent.mkdir(parents=True)
        temperature.write_text("42000")
        temperature.with_name("type").write_text("soc")
        runner.write_json(self.root / "baseline.json", {"status": "pass", "boot_id": "boot"})
        read_text = Path.read_text
        workload_started = False

        def finish_workload(*args, **kwargs):
            nonlocal workload_started
            workload_started = True
            return {}

        def read_path(path, *args, **kwargs):
            if workload_started and path == temperature:
                raise OSError(errno.ENXIO, "No such device or address")
            return read_text(path, *args, **kwargs)

        stdout = io.StringIO()
        with mock.patch.object(runner, "SYS", sysfs), mock.patch.object(runner, "boot_id", return_value="boot"), \
                mock.patch.object(runner, "workload", side_effect=finish_workload), \
                mock.patch.object(Path, "read_text", read_path), contextlib.redirect_stdout(stdout):
            code = runner.main(["--output", str(self.root), "memory"])

        self.assertEqual(code, 1)
        result = json.loads((self.root / "memory.json").read_text())
        self.assertEqual(json.loads(stdout.getvalue()), result)
        self.assertIn("[Errno 6] No such device or address", result["error"])
        self.assertIn(str(temperature), result["error"])
        self.assertEqual(result["telemetry"]["error"], result["error"])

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
            self.assertIn("--filename=data.bin", argv)
            path = Path(kwargs["cwd"]) / "data.bin"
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

    def test_storage_rechecks_the_same_file_and_detects_corruption_after_reboot(self):
        args = runner.parse_args(["--output", str(self.root), "storage", "--retain-reference", "--size-mib", "1"])
        payload = b"x" * 1024 * 1024
        digest = hashlib.sha256(payload).hexdigest()
        fio_inode = None
        mount = {"uuid": "11111111-1111-1111-1111-111111111111", "fsroot": "/@linux"}

        def command(argv, timeout, logfile, monitor=None, **kwargs):
            nonlocal fio_inode
            if argv[0] == "fio":
                path = Path(kwargs["cwd"]) / "data.bin"
                path.write_bytes(payload)
                fio_inode = path.stat().st_ino
                runner.write_json(self.root / "storage-fio.json", {"jobs": [{"error": 0,
                    "write": {"io_bytes": len(payload)}, "read": {"io_bytes": len(payload)}}]})
            else:
                self.assertEqual(argv[0], "sha256sum")
                checksum = hashlib.sha256(Path(argv[-1]).read_bytes()).hexdigest()
                Path(logfile).write_text(f"{checksum}  {argv[-1]}\n")
            return {"returncode": 0}

        with mock.patch.object(runner, "verify_ufs_storage", return_value={"root": str(self.root), "mount": mount}), \
                mock.patch.object(runner, "storage_mount", return_value=mount) as current_mount, \
                mock.patch.object(runner, "run_command", side_effect=command) as execute, \
                mock.patch.object(runner, "boot_id", return_value="before") as boot:
            reference = runner.workload(args, None)["reference"]
            path = Path(reference["path"])
            self.assertEqual(path.stat().st_ino, fio_inode)
            self.assertEqual((reference["boot_id"], reference["sha256"]), ("before", digest))
            first_inode = fio_inode
            with mock.patch.object(runner, "run_command", side_effect=runner.StageFailure("fio failed")):
                with self.assertRaisesRegex(runner.StageFailure, "fio failed"):
                    runner.workload(args, None)
            self.assertEqual(path.stat().st_ino, first_inode)
            reference = runner.workload(args, None)["reference"]
            self.assertEqual(path.stat().st_ino, fio_inode)
            self.assertNotEqual(fio_inode, first_inode)

            after = runner.parse_args(["--output", str(self.root), "storage-after-reboot",
                "--expected-boot-id", "after", "--expected-sha256", digest, "--size-mib", "1",
                "--expected-uuid", mount["uuid"], "--expected-fsroot", mount["fsroot"],
                "--expected-inode", str(fio_inode)])
            with self.assertRaisesRegex(runner.StageFailure, "Expected boot after"):
                runner.storage_after_reboot(after)
            self.assertEqual(execute.call_count, 4)
            boot.return_value = "after"
            self.assertEqual(runner.storage_after_reboot(after)["sha256"], digest)
            self.assertEqual(path.stat().st_ino, fio_inode)
            current_mount.return_value = {**mount, "fsroot": "/@other"}
            with self.assertRaisesRegex(runner.StageFailure, "reference identity changed"):
                runner.storage_after_reboot(after)
            current_mount.return_value = mount
            with path.open("r+b") as stream:
                stream.write(b"y")
            with self.assertRaisesRegex(runner.StageFailure, "SHA-256 changed"):
                runner.storage_after_reboot(after)
            copy = path.with_name("copy.bin")
            copy.write_bytes(payload)
            copy.replace(path)
            self.assertNotEqual(path.stat().st_ino, fio_inode)
            with self.assertRaisesRegex(runner.StageFailure, "reference identity changed"):
                runner.storage_after_reboot(after)
            path.unlink()
            with self.assertRaises(FileNotFoundError):
                runner.storage_after_reboot(after)
            self.assertFalse(path.exists())

    def test_removable_storage_rejects_mount_fallback_and_fixed_disk(self):
        filesystem = {"filesystems": [{"fstype": "vfat", "source": "/dev/sda1", "target": "/"}]}
        disk = {"blockdevices": [{"name": "/dev/sda", "type": "disk", "tran": "sata", "rm": False}]}
        original_stat = os.stat
        with mock.patch.object(runner, "command_json", return_value=filesystem) as command, \
                mock.patch.object(runner.stat, "S_ISBLK", return_value=True), \
                mock.patch.object(runner.os, "stat", wraps=os.stat) as mocked_stat:
            with self.assertRaisesRegex(runner.StageFailure, "must be a mounted filesystem"):
                runner.verify_storage(self.root, self.root, removable=True)
            filesystem["filesystems"][0]["target"] = str(self.root.resolve())
            mocked_stat.side_effect = lambda path, *a, **kw: (
                SimpleNamespace(st_mode=0) if str(path) == "/dev/sda1" else original_stat(path, *a, **kw))
            command.side_effect = [filesystem, disk, filesystem, disk]
            with self.assertRaisesRegex(runner.StageFailure, "not verified removable"):
                runner.verify_storage(self.root, self.root, removable=True)
            disk["blockdevices"][0]["tran"] = "usb"
            result = runner.verify_storage(self.root, self.root, removable=True)
            self.assertEqual(result["removable_disks"], ["/dev/sda"])

    def test_storage_retry_preserves_reference_when_final_monitor_sample_fails(self):
        args = ["--output", str(self.root), "storage", "--retain-reference", "--size-mib", "1"]
        runner.write_json(self.root / "baseline.json", {"status": "pass", "boot_id": "before"})
        mount = {"uuid": "11111111-1111-1111-1111-111111111111", "fsroot": "/@linux"}
        real_command = runner.run_command
        attempt = 0

        def command(argv, *positional, **kwargs):
            nonlocal attempt
            if argv[0] != "fio":
                return real_command(argv, *positional, **kwargs)
            attempt += 1
            path = Path(kwargs["cwd"]) / "data.bin"
            path.write_bytes(bytes([attempt]) * 1048576)
            runner.write_json(self.root / "storage-fio.json", {"jobs": [
                {"error": 0, "write": {"io_bytes": 1048576}, "read": {"io_bytes": 1048576}}]})
            return {"returncode": 0}

        with mock.patch.object(runner, "boot_id", return_value="before"), \
                mock.patch.object(runner, "verify_ufs_storage", return_value={"root": str(self.root), "mount": mount}), \
                mock.patch.object(runner, "run_command", side_effect=command), \
                mock.patch.object(runner.Monitor, "sample") as sample, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(runner.main(args), 0)
            retained = self.root / runner.STORAGE_REFERENCE
            original = json.loads((self.root / "storage.json").read_text())["reference"]
            sample.side_effect = [None, runner.StageFailure("Final thermal sample failed")]
            self.assertEqual(runner.main(args), 1)
            failed = json.loads((self.root / "storage.json").read_text())
            self.assertIn("Final thermal sample failed", failed["error"])
            self.assertNotIn("reference", failed)
            self.assertEqual(retained.stat().st_ino, original["inode"])
            self.assertEqual(hashlib.sha256(retained.read_bytes()).hexdigest(), original["sha256"])
            self.assertEqual(list(self.root.glob(".storage-reference-*")), [])
            sample.side_effect = None
            self.assertEqual(runner.main(args), 0)
            replacement = json.loads((self.root / "storage.json").read_text())["reference"]
            self.assertEqual(replacement["path"], str(retained.resolve()))
            self.assertEqual(replacement["inode"], retained.stat().st_ino)
            self.assertNotEqual(replacement["inode"], original["inode"])
            self.assertEqual(list(self.root.glob(".storage-reference-*")), [])

    def test_removable_storage_refuses_replaced_mount_before_creating_scratch(self):
        args = runner.parse_args(["--output", str(self.root), "storage-removable",
                                 "--storage-root", str(self.root)])
        verified = {"root": str(self.root), "mount": {"id": 42}}
        with mock.patch.object(runner, "verify_storage", return_value=verified), \
                mock.patch.object(runner, "read_text", return_value="pos:\t0\nmnt_id:\t24\n"), \
                mock.patch.object(runner, "run_command") as command:
            with self.assertRaisesRegex(runner.StageFailure, "Selected removable mount changed"):
                runner.workload(args, None)
        command.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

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
        for relative in SELFTESTS:
            binary = self.root / 'selftests' / relative
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_text("placeholder")
            binary.chmod(0o700)
        (self.root / "manifest.json").write_text(json.dumps({"selftests": [{"path": "selftests/" + name} for name in SELFTESTS]}))
        args = SimpleNamespace(stage="selftests", output=self.root, selftest_dir=self.root / 'selftests', timeout=5)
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
            path = Path(kwargs["cwd"]) / "data.bin"
            seen.append(path)
            path.write_bytes(b"partial")
            raise runner.StageFailure("fake fio failure")
        with mock.patch.object(runner, "verify_ufs_storage", return_value={"root": str(self.root)}), \
                mock.patch.object(runner, "run_command", side_effect=failed_command):
            with self.assertRaisesRegex(runner.StageFailure, "fake fio failure"):
                runner.workload(args, None)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].parent.name.startswith("fone-nightly-fio-"))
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
