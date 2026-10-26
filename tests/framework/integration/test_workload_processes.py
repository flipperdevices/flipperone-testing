import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from tests.framework.fakes.workload_agent import runner


class DutRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_command_failure_and_missing_dependency_are_not_passes(self):
        with self.assertRaisesRegex(runner.StageFailure, "exited 4"):
            runner.run_command([sys.executable, "-c", "raise SystemExit(4)"], 3, self.root / "skip.log")
        with self.assertRaises(runner.StageFailure) as caught:
            runner.run_command(["fone-nightly-does-not-exist"], 3, self.root / "missing.log")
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
