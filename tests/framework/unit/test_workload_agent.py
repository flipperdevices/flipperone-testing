import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from fone_testing.platforms.linux.tools import Memtester, StressNg
from fone_testing.domains.storage.operations import STORAGE_REFERENCE
from fone_testing.platforms.linux.workloads import command_plan
from tests.framework.fakes import scenario_loader

# The launcher, the health, storage and kselftest stages and the stage services they share, loaded the DUT way.
launcher = scenario_loader.load('launcher')
health = scenario_loader.load('health')
storage = scenario_loader.load('storage')
kselftest = scenario_loader.load('kselftest')
watchdog = scenario_loader.load('_watchdog')


class DutRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # A stage writes only into a directory named results; the fake DUT root shares it.
        self.root = Path(self.temporary.name) / "results"
        self.root.mkdir()

    def test_dmesg_only_new_lines_and_ring_buffer_loss(self):
        old = "[1] old BUG: already present\n[2] ready"
        new = old + "\n[3] ordinary device warning"
        delta = health.new_dmesg_lines(old, new)
        self.assertEqual(delta, "[3] ordinary device warning")
        self.assertEqual(health.kernel_events(delta), [])
        with self.assertRaisesRegex(watchdog.StageFailure, "continuity lost"):
            health.new_dmesg_lines(old, "[50] different boot or log wrapped")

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
        with mock.patch.object(watchdog, "PROC", proc), mock.patch.object(watchdog, "SYS", sysfs), \
                mock.patch.object(watchdog, "boot_id", return_value="boot"), \
                mock.patch.object(watchdog, "run_command", side_effect=checked_dmesg):
            baseline = health.baseline(args)
            watchdog.write_json(self.root / "baseline.json", {"status": "pass", **baseline})
            result = health.final_check(args)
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
                output = self.root / f"fatal-{index}" / "results"
                output.parent.mkdir()
                def fatal_dmesg(argv, timeout, logfile):
                    Path(logfile).write_text(f"[0.1] {fault}\n")
                with mock.patch.object(watchdog, "PROC", proc), \
                        mock.patch.object(watchdog, "SYS", self.root / "missing-sys"), \
                        mock.patch.object(watchdog, "boot_id", return_value="candidate-boot"), \
                        mock.patch.object(watchdog, "run_command", side_effect=fatal_dmesg), \
                        mock.patch("sys.stdin", io.StringIO(json.dumps({"output": str(output)}))), \
                        contextlib.redirect_stdout(io.StringIO()):
                    code = health.main(["baseline"])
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
        self.assertEqual(health.kernel_events(benign), [])
        text = "Kernel panic - not syncing\nOut of memory: Killed process 20\nBTRFS error (device sda4): checksum mismatch\nNETDEV WATCHDOG: eth0"
        self.assertEqual({event["kind"] for event in health.kernel_events(text)},
                         {"panic", "oom", "storage_io", "network_watchdog"})

    def test_hot_sample_is_saved_before_monitor_aborts(self):
        sysfs = self.root / "sys"
        zone = sysfs / "class/thermal/thermal_zone0"
        zone.mkdir(parents=True)
        (zone / "temp").write_text("98000")
        (zone / "type").write_text("soc")
        with mock.patch.object(watchdog, "SYS", sysfs), mock.patch.object(watchdog, "boot_id", return_value="boot"):
            monitor = watchdog.Monitor(self.root, "cpu", "boot", max_temp_mc=95000)
            with self.assertRaisesRegex(watchdog.StageFailure, "Thermal limit"):
                monitor.sample()
        csv = (self.root / "telemetry.csv").read_text()
        self.assertIn("98000", csv)
        self.assertIn("+00:00", csv)

    def test_monitor_rejects_changed_boot_id(self):
        with mock.patch.object(watchdog, "boot_id", return_value="unexpected"):
            with self.assertRaisesRegex(watchdog.StageFailure, "boot_id changed"):
                watchdog.Monitor(self.root, "memory", "expected").sample()

    def test_network_counters_preserve_missing_values_and_report_real_deltas(self):
        sysfs = self.root / "sys"
        statistics = sysfs / "class/net/end0/statistics"
        statistics.mkdir(parents=True)
        (statistics / "rx_bytes").write_text("150")
        (statistics / "rx_errors").write_text("2")
        (statistics / "tx_dropped").write_text("1")
        with mock.patch.object(watchdog, "SYS", sysfs):
            current = health.network_counters()
        self.assertEqual(current["end0"]["rx_bytes"], 150)
        self.assertIsNone(current["end0"]["tx_packets"])
        previous = {"end0": {"rx_bytes": 100, "rx_errors": 2, "tx_dropped": 5}}
        report = health.network_counter_report(previous, current, same_boot=True)
        self.assertEqual(report["delta"]["end0"]["rx_bytes"], 50)
        self.assertEqual(report["delta"]["end0"]["rx_errors"], 0)
        self.assertIsNone(report["delta"]["end0"]["tx_dropped"])
        self.assertEqual(report["reset_counters"], ["end0:tx_dropped"])

    def test_network_counters_are_not_subtracted_across_planned_reboot(self):
        previous = {"end0": {"rx_bytes": 9000, "rx_errors": 2}}
        current = {"end0": {"rx_bytes": 100, "rx_errors": 0}}
        report = health.network_counter_report(previous, current, same_boot=False)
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
        with mock.patch.object(watchdog, "SYS", sysfs):
            inventory = health.usb_inventory()
        self.assertTrue(inventory["available"])
        self.assertEqual(len(inventory["devices"]), 1)
        self.assertEqual(inventory["devices"][0]["sysfs_name"], "1-2")
        self.assertEqual(inventory["devices"][0]["idVendor"], "37c1")
        self.assertIsNone(inventory["devices"][0]["product"])
        with mock.patch.object(watchdog, "SYS", self.root / "missing-sys"):
            self.assertEqual(health.usb_inventory(), {"available": False, "devices": []})

    def test_cleanup_reaps_darwin_zombie_before_retrying_group_signal(self):
        for at_probe in (False, True):
            with self.subTest(at_probe=at_probe):
                process = mock.Mock(pid=12345)
                process.poll.return_value = 0
                signals = ([None] if at_probe else []) + [PermissionError('zombie'), ProcessLookupError()]
                if at_probe:
                    signals.append(ProcessLookupError())
                with mock.patch.object(watchdog.sys, 'platform', 'darwin'), \
                        mock.patch.object(watchdog.os, 'killpg', side_effect=signals):
                    watchdog.terminate_group(process)
                self.assertEqual(process.wait.call_args_list,
                                 [mock.call(timeout=0.1), mock.call(timeout=2)])

    def test_cleanup_does_not_hide_a_real_group_permission_error(self):
        for platform, exited in (('darwin', None), ('darwin', 0), ('linux', 0)):
            with self.subTest(platform=platform, exited=exited):
                process = mock.Mock(pid=12345)
                process.poll.return_value = exited
                if exited is None:
                    process.wait.side_effect = subprocess.TimeoutExpired('child', 0.1)
                with mock.patch.object(watchdog.sys, 'platform', platform), \
                        mock.patch.object(watchdog.os, 'killpg', side_effect=PermissionError('denied')):
                    with self.assertRaises(PermissionError):
                        watchdog.terminate_group(process)

    def test_a_group_that_ends_within_the_grace_gets_no_sigkill(self):
        # The group's pid may belong to a new group once this one is gone: no SIGKILL may follow.
        calls = []

        def killpg(pgid, sig):
            calls.append(sig)
            if sig == 0 and signal.SIGTERM in calls:
                raise ProcessLookupError()

        process = mock.Mock(pid=12345)
        process.poll.return_value = 0
        with mock.patch.object(watchdog.os, 'killpg', side_effect=killpg):
            watchdog.terminate_group(process)
        self.assertEqual(calls, [signal.SIGTERM, 0])
        self.assertNotIn(signal.SIGKILL, calls)
        process.wait.assert_called_once_with(timeout=2)

    def test_a_group_alive_at_the_deadline_gets_one_sigkill(self):
        calls = []
        process = mock.Mock(pid=12345)
        process.poll.return_value = None
        with mock.patch.object(watchdog.os, 'killpg', side_effect=lambda pgid, sig: calls.append((pgid, sig))):
            watchdog.terminate_group(process, grace=0.2)
        self.assertEqual(calls[0], (12345, signal.SIGTERM))
        self.assertEqual(calls[-1], (12345, signal.SIGKILL))
        self.assertEqual([sig for _, sig in calls].count(signal.SIGKILL), 1)
        self.assertEqual({sig for _, sig in calls[1:-1]}, {0})
        process.wait.assert_called_once_with(timeout=2)

    def test_workload_never_starts_after_unintended_reboot(self):
        watchdog.write_json(self.root / "baseline.json", {"status": "pass", "boot_id": "old"})
        plan = {**command_plan([StressNg().vm(), Memtester().check()], budget=60, host_verdict="memtester"),
                "output": str(self.root)}
        with mock.patch.object(watchdog, "boot_id", return_value="new"), \
                mock.patch.object(watchdog, "run_command") as run_command, \
                mock.patch("sys.stdin", io.StringIO(json.dumps(plan))), \
                contextlib.redirect_stdout(io.StringIO()):
            code = launcher.main(["launch", "memory"])
        self.assertEqual(code, 1)
        run_command.assert_not_called()
        result = json.loads((self.root / "memory.json").read_text())
        self.assertIn("boot_id changed", result["telemetry"]["error"])
        self.assertEqual(result["status"], "error")
        self.assertIn("boot_id changed", result["error"])

    def test_fio_requires_complete_write_and_verify(self):
        path = self.root / "fio.json"
        path.write_text(json.dumps({"jobs": [{"error": 0, "write": {"io_bytes": 1024}, "read": {"io_bytes": 512}}]}))
        with self.assertRaisesRegex(watchdog.StageFailure, "incomplete"):
            storage.validate_fio_result(path, 1024)
        path.write_text(json.dumps({"jobs": [{"error": 0, "write": {"io_bytes": 1024}, "read": {"io_bytes": 1024}}]}))
        self.assertEqual(storage.validate_fio_result(path, 1024)["verified_bytes"], 1024)
        path.write_text(json.dumps({"jobs": [{"error": 84}]}))
        with self.assertRaisesRegex(watchdog.StageFailure, "error 84"):
            storage.validate_fio_result(path, 1024)

    def test_storage_completes_verification_within_cap_without_time_based_cutoff(self):
        args = storage.parse_request("ufs", {"output": str(self.root)})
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
            watchdog.write_json(self.root / "storage-fio.json", {"jobs": [{"error": 0,
                "write": {"io_bytes": 134217728}, "read": {"io_bytes": 134217728}}]})
            return {"returncode": 0}
        with mock.patch.object(storage, "verify_ufs_storage", return_value={"root": str(self.root)}), \
                mock.patch.object(watchdog, "run_command", side_effect=command):
            result = storage.workload(args, None)
        self.assertEqual(result["verification"]["verified_bytes"], 134217728)
        self.assertFalse(paths[0].parent.exists())

    def test_storage_rejects_overlay_and_non_ufs(self):
        with mock.patch.object(storage, "command_json", return_value={"filesystems": [{"fstype": "overlay"}]}):
            with self.assertRaisesRegex(watchdog.StageFailure, "Unsupported storage"):
                storage.verify_ufs_storage(self.root, self.root)
        values = [
            {"filesystems": [{"fstype": "ext4", "source": "/dev/sda1", "target": "/"}]},
            {"blockdevices": [{"name": "/dev/sda1", "type": "part", "children": [
                {"name": "/dev/sda", "type": "disk", "tran": "sata"}]}]},
        ]
        original_stat = os.stat
        with mock.patch.object(storage, "command_json", side_effect=values), \
                mock.patch.object(storage.stat, "S_ISBLK", return_value=True), \
                mock.patch.object(storage.os, "stat", wraps=os.stat) as mocked_stat, \
                mock.patch.object(storage, "is_ufs_driver", return_value=False):
            mocked_stat.side_effect = lambda path, *a, **k: SimpleNamespace(st_mode=0) if str(path) == "/dev/sda1" else original_stat(path, *a, **k)
            with self.assertRaisesRegex(watchdog.StageFailure, "not verified UFS"):
                storage.verify_ufs_storage(self.root, self.root)

    def test_storage_rechecks_the_same_file_and_detects_corruption_after_reboot(self):
        args = storage.parse_request("ufs", {"output": str(self.root), "retain_reference": True, "size_mib": 1,
                                             "reference_name": STORAGE_REFERENCE})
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
                watchdog.write_json(self.root / "storage-fio.json", {"jobs": [{"error": 0,
                    "write": {"io_bytes": len(payload)}, "read": {"io_bytes": len(payload)}}]})
            else:
                self.assertEqual(argv[0], "sha256sum")
                checksum = hashlib.sha256(Path(argv[-1]).read_bytes()).hexdigest()
                Path(logfile).write_text(f"{checksum}  {argv[-1]}\n")
            return {"returncode": 0}

        with mock.patch.object(storage, "verify_ufs_storage", return_value={"root": str(self.root), "mount": mount}), \
                mock.patch.object(storage, "storage_mount", return_value=mount) as current_mount, \
                mock.patch.object(watchdog, "run_command", side_effect=command) as execute, \
                mock.patch.object(watchdog, "boot_id", return_value="before") as boot:
            reference = storage.workload(args, None)["reference"]
            path = Path(reference["path"])
            self.assertEqual(path.stat().st_ino, fio_inode)
            self.assertEqual((reference["boot_id"], reference["sha256"]), ("before", digest))
            first_inode = fio_inode
            with mock.patch.object(watchdog, "run_command", side_effect=watchdog.StageFailure("fio failed")):
                with self.assertRaisesRegex(watchdog.StageFailure, "fio failed"):
                    storage.workload(args, None)
            self.assertEqual(path.stat().st_ino, first_inode)
            reference = storage.workload(args, None)["reference"]
            self.assertEqual(path.stat().st_ino, fio_inode)
            self.assertNotEqual(fio_inode, first_inode)

            after = storage.parse_request("after-reboot", {"output": str(self.root),
                "expected_boot_id": "after", "expected_sha256": digest, "size_mib": 1,
                "expected_uuid": mount["uuid"], "expected_fsroot": mount["fsroot"],
                "expected_inode": fio_inode, "reference_name": STORAGE_REFERENCE})
            with self.assertRaisesRegex(watchdog.StageFailure, "Expected boot after"):
                storage.storage_after_reboot(after)
            self.assertEqual(execute.call_count, 4)
            boot.return_value = "after"
            self.assertEqual(storage.storage_after_reboot(after)["sha256"], digest)
            self.assertEqual(path.stat().st_ino, fio_inode)
            current_mount.return_value = {**mount, "fsroot": "/@other"}
            with self.assertRaisesRegex(watchdog.StageFailure, "reference identity changed"):
                storage.storage_after_reboot(after)
            current_mount.return_value = mount
            with path.open("r+b") as stream:
                stream.write(b"y")
            with self.assertRaisesRegex(watchdog.StageFailure, "SHA-256 changed"):
                storage.storage_after_reboot(after)
            copy = path.with_name("copy.bin")
            copy.write_bytes(payload)
            copy.replace(path)
            self.assertNotEqual(path.stat().st_ino, fio_inode)
            with self.assertRaisesRegex(watchdog.StageFailure, "reference identity changed"):
                storage.storage_after_reboot(after)
            path.unlink()
            with self.assertRaises(FileNotFoundError):
                storage.storage_after_reboot(after)
            self.assertFalse(path.exists())

    def test_removable_storage_rejects_mount_fallback_and_fixed_disk(self):
        filesystem = {"filesystems": [{"fstype": "vfat", "source": "/dev/sda1", "target": "/"}]}
        disk = {"blockdevices": [{"name": "/dev/sda", "type": "disk", "tran": "sata", "rm": False}]}
        original_stat = os.stat
        with mock.patch.object(storage, "command_json", return_value=filesystem) as command, \
                mock.patch.object(storage.stat, "S_ISBLK", return_value=True), \
                mock.patch.object(storage.os, "stat", wraps=os.stat) as mocked_stat:
            with self.assertRaisesRegex(watchdog.StageFailure, "must be a mounted filesystem"):
                storage.verify_storage(self.root, self.root, removable=True)
            filesystem["filesystems"][0]["target"] = str(self.root.resolve())
            mocked_stat.side_effect = lambda path, *a, **kw: (
                SimpleNamespace(st_mode=0) if str(path) == "/dev/sda1" else original_stat(path, *a, **kw))
            command.side_effect = [filesystem, disk, filesystem, disk]
            with self.assertRaisesRegex(watchdog.StageFailure, "not verified removable"):
                storage.verify_storage(self.root, self.root, removable=True)
            disk["blockdevices"][0]["tran"] = "usb"
            result = storage.verify_storage(self.root, self.root, removable=True)
            self.assertEqual(result["removable_disks"], ["/dev/sda"])

    def test_storage_retry_preserves_reference_when_final_monitor_sample_fails(self):
        request = json.dumps({"output": str(self.root), "retain_reference": True, "size_mib": 1,
                              "reference_name": STORAGE_REFERENCE})

        def stage():
            with mock.patch("sys.stdin", io.StringIO(request)):
                return storage.main(["ufs"])
        watchdog.write_json(self.root / "baseline.json", {"status": "pass", "boot_id": "before"})
        mount = {"uuid": "11111111-1111-1111-1111-111111111111", "fsroot": "/@linux"}
        real_command = watchdog.run_command
        attempt = 0

        def command(argv, *positional, **kwargs):
            nonlocal attempt
            if argv[0] != "fio":
                return real_command(argv, *positional, **kwargs)
            attempt += 1
            path = Path(kwargs["cwd"]) / "data.bin"
            path.write_bytes(bytes([attempt]) * 1048576)
            watchdog.write_json(self.root / "storage-fio.json", {"jobs": [
                {"error": 0, "write": {"io_bytes": 1048576}, "read": {"io_bytes": 1048576}}]})
            return {"returncode": 0}

        with mock.patch.object(watchdog, "boot_id", return_value="before"), \
                mock.patch.object(storage, "verify_ufs_storage", return_value={"root": str(self.root), "mount": mount}), \
                mock.patch.object(watchdog, "run_command", side_effect=command), \
                mock.patch.object(watchdog.Monitor, "sample") as sample, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(stage(), 0)
            retained = self.root / STORAGE_REFERENCE
            original = json.loads((self.root / "storage.json").read_text())["reference"]
            sample.side_effect = [None, watchdog.StageFailure("Final thermal sample failed")]
            self.assertEqual(stage(), 1)
            failed = json.loads((self.root / "storage.json").read_text())
            self.assertIn("Final thermal sample failed", failed["error"])
            self.assertNotIn("reference", failed)
            self.assertEqual(retained.stat().st_ino, original["inode"])
            self.assertEqual(hashlib.sha256(retained.read_bytes()).hexdigest(), original["sha256"])
            self.assertEqual(list(self.root.glob(".storage-reference-*")), [])
            sample.side_effect = None
            self.assertEqual(stage(), 0)
            replacement = json.loads((self.root / "storage.json").read_text())["reference"]
            self.assertEqual(replacement["path"], str(retained.resolve()))
            self.assertEqual(replacement["inode"], retained.stat().st_ino)
            self.assertNotEqual(replacement["inode"], original["inode"])
            self.assertEqual(list(self.root.glob(".storage-reference-*")), [])

    def test_removable_storage_refuses_replaced_mount_before_creating_scratch(self):
        args = storage.parse_request("removable", {"output": str(self.root), "storage_root": str(self.root)})
        verified = {"root": str(self.root), "mount": {"id": 42}}
        with mock.patch.object(storage, "verify_storage", return_value=verified), \
                mock.patch.object(watchdog, "read_text", return_value="pos:\t0\nmnt_id:\t24\n"), \
                mock.patch.object(watchdog, "run_command") as command:
            with self.assertRaisesRegex(watchdog.StageFailure, "Selected removable mount changed"):
                storage.workload(args, None)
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
        with mock.patch.object(watchdog, "SYS", sysfs):
            self.assertTrue(storage.is_ufs_driver("sda"))
            self.assertFalse(storage.is_ufs_driver("missing"))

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
        with mock.patch.object(watchdog, "SYS", sysfs), \
                mock.patch.object(storage, "command_json", side_effect=values), \
                mock.patch.object(storage.stat, "S_ISBLK", return_value=True), \
                mock.patch.object(storage.os, "stat", side_effect=fake_stat), \
                mock.patch.object(storage, "is_ufs_driver", return_value=False):
            with self.assertRaisesRegex(watchdog.StageFailure, "not verified UFS"):
                storage.verify_ufs_storage(self.root, self.root)

    def test_selftest_cannot_pass_by_skipping_every_case(self):
        for relative in kselftest.SELFTESTS:
            binary = self.root / relative
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_text("placeholder")
            binary.chmod(0o700)
        args = SimpleNamespace(stage="selftests", output=self.root, selftest_dir=self.root, timeout=5)
        def command(argv, timeout, logfile, monitor, **kwargs):
            Path(logfile).write_text("TAP version 13\n1..1\nok 1 feature # SKIP absent\n")
            return {"returncode": 0}
        with mock.patch.object(watchdog, "run_command", side_effect=command):
            with self.assertRaisesRegex(watchdog.StageFailure, "all skipped"):
                kselftest.workload(args, None)

    def test_storage_uses_own_file_and_cleans_it_after_failure(self):
        args = SimpleNamespace(stage="storage", output=self.root, storage_root=self.root,
                               size_mib=1, timeout=5)
        seen = []
        def failed_command(argv, *unused, **kwargs):
            path = Path(kwargs["cwd"]) / "data.bin"
            seen.append(path)
            path.write_bytes(b"partial")
            raise watchdog.StageFailure("fake fio failure")
        with mock.patch.object(storage, "verify_ufs_storage", return_value={"root": str(self.root)}), \
                mock.patch.object(watchdog, "run_command", side_effect=failed_command):
            with self.assertRaisesRegex(watchdog.StageFailure, "fake fio failure"):
                storage.workload(args, None)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].parent.name.startswith("fone-nightly-fio-"))
        self.assertFalse(seen[0].parent.exists())

    def test_failed_baseline_attempt_preserves_successful_baseline(self):
        original = {"status": "pass", "boot_id": "old"}
        watchdog.write_json(self.root / "baseline.json", original)
        with mock.patch.object(health, "baseline", side_effect=watchdog.StageFailure("already exists")), \
                mock.patch("sys.stdin", io.StringIO(json.dumps({"output": str(self.root)}))), \
                contextlib.redirect_stdout(io.StringIO()):
            code = health.main(["baseline"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads((self.root / "baseline.json").read_text()), original)
        self.assertEqual(json.loads((self.root / "baseline-attempt.json").read_text())["status"], "error")

    def test_planned_reboot_checks_early_boot_errors(self):
        watchdog.write_json(self.root / "baseline.json", {"status": "pass", "boot_id": "old"})
        (self.root / "baseline-dmesg.log").write_text("old successful boot")
        args = SimpleNamespace(output=self.root, expected_boot_id="new", max_temp_mc=None)
        def dmesg(argv, timeout, logfile):
            Path(logfile).write_text("[0.1] BTRFS error (device sda4): I/O error")
        with mock.patch.object(watchdog, "boot_id", return_value="new"), \
                mock.patch.object(watchdog, "run_command", side_effect=dmesg):
            with self.assertRaisesRegex(watchdog.StageFailure, "new kernel fault"):
                health.final_check(args)
        events = json.loads((self.root / "kernel-events.json").read_text())
        self.assertEqual(events[0]["kind"], "storage_io")

    def test_unplanned_reboot_never_reads_logs_as_a_pass(self):
        watchdog.write_json(self.root / "baseline.json", {"status": "pass", "boot_id": "old"})
        args = SimpleNamespace(output=self.root, expected_boot_id=None)
        with mock.patch.object(watchdog, "boot_id", return_value="new"), \
                mock.patch.object(watchdog, "run_command") as command:
            with self.assertRaisesRegex(watchdog.StageFailure, "Unexpected reboot"):
                health.final_check(args)
            command.assert_not_called()
