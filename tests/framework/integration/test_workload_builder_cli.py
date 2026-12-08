import os
import json
from tests.product.compute.selftests import SPEC, SELFTESTS
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
from tests.framework.fakes.workload_bundle import (
    SOURCE, builder, elf, job_fixture, source_fixture, prepared_full_fixture, fake_selftests,
)


class BuildToolsTests(unittest.TestCase):
    def test_compact_cli_roundtrip_reconstructs_identical_full_bundle_without_compiler(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            runtime, full = prepared_full_fixture(root)
            compact, assembled = root / "compact", root / "assembled"
            with mock.patch.object(builder, "run", side_effect=AssertionError("no external commands allowed")):
                builder.main(["--pack-prepared", str(full), "--output", str(compact)])
                builder.main(["--assemble-prepared", str(compact), "--runtime-bundle", str(runtime),
                              "--output", str(assembled)])
            self.assertEqual({p.relative_to(compact).as_posix() for p in compact.rglob("*") if p.is_file()},
                             builder.prepared_files(json.loads((compact / 'manifest.json').read_text())) | {"SHA256SUMS"})
            self.assertFalse(any((compact / name).exists() for name in builder.RUNTIME_PREFIXES))
            full_manifest, full_sums = builder.verify_bundle(full)
            result_manifest, result_sums = builder.verify_bundle(assembled)
            self.assertEqual(result_manifest, full_manifest)
            self.assertEqual(result_sums, full_sums)
            self.assertEqual((full / "SHA256SUMS").read_bytes(), (assembled / "SHA256SUMS").read_bytes())
            for name in full_sums:
                self.assertEqual((full / name).read_bytes(), (assembled / name).read_bytes())
                self.assertEqual((full / name).stat().st_mode & 0o777, (assembled / name).stat().st_mode & 0o777)

    def test_in_job_rebuilds_selected_selftests_and_reuses_verified_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            args, output, installed = job_fixture(Path(directory).resolve())
            def build(root, archive, work, jobs, *, specification):
                self.assertEqual(jobs, 2)
                self.assertEqual(archive.read_bytes(), b"fixture source archive")
                return fake_selftests(root, b"new")
            with mock.patch.object(builder.sys, "platform", "linux"), \
                 mock.patch.object(builder.os, "geteuid", return_value=1000), \
                 mock.patch.object(builder, "toolchain_state", return_value=("fixture gcc", installed)), \
                 mock.patch.object(builder, "source_archive", side_effect=source_fixture), \
                 mock.patch.object(builder, "build_selftests", side_effect=build), \
                 mock.patch.object(builder.shutil, "disk_usage", return_value=SimpleNamespace(free=20 * 1024**3)), \
                 mock.patch.object(builder, "run", side_effect=AssertionError("unexpected external command")):
                builder.build_in_job(args, output)
            manifest, sums = builder.verify_bundle(output)
            self.assertEqual(manifest["kernel_revision"], "c" * 40)
            self.assertEqual(manifest["runtime_source_manifest_sha256"], builder.sha256(args.runtime_bundle / "manifest.json"))
            self.assertEqual(manifest["build_mode"], "unprivileged-job")
            self.assertEqual(len(manifest["selftests"]), len(SELFTESTS))
            self.assertEqual((output / "selftests/rseq/basic_test").read_bytes(), elf() + b"new")
            self.assertEqual((output / "packages/runtime.deb").read_bytes(), b"fixture package")
            self.assertEqual((output / "bin/fio").stat().st_mode & 0o777, 0o755)
            self.assertIn("runtime-provenance.json", sums)
            self.assertIn("toolchain-provenance.json", sums)
            self.assertIsNone(builder.DEADLINE)
            self.assertEqual(list(output.parent.glob("fone-nightly-build-*")), [])

    def test_failed_build_never_publishes_partial_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            args, output, installed = job_fixture(Path(directory).resolve())
            with mock.patch.object(builder.sys, "platform", "linux"), \
                 mock.patch.object(builder.os, "geteuid", return_value=1000), \
                 mock.patch.object(builder, "toolchain_state", return_value=("fixture gcc", installed)), \
                 mock.patch.object(builder, "source_archive", side_effect=source_fixture), \
                 mock.patch.object(builder, "build_selftests", side_effect=RuntimeError("compile failed")), \
                 mock.patch.object(builder.shutil, "disk_usage", return_value=SimpleNamespace(free=20 * 1024**3)):
                with self.assertRaisesRegex(RuntimeError, "compile failed"):
                    builder.build_in_job(args, output)
            self.assertEqual(list(output.iterdir()), [])
            self.assertEqual(list(output.parent.glob("fone-nightly-build-*")), [])
            self.assertIsNone(builder.DEADLINE)

    def test_command_timeout_kills_descendants_and_enforces_output_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "descendant-survived"
            child = "import time,pathlib;time.sleep(.6);pathlib.Path(" + repr(str(marker)) + ").touch()"
            parent = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(child) + "]);time.sleep(5)"
            with self.assertRaises(subprocess.TimeoutExpired):
                builder.run([sys.executable, "-c", parent], timeout=.2)
            time.sleep(.6)
            self.assertFalse(marker.exists())
            with mock.patch.object(builder, "MAX_CAPTURE_BYTES", 10):
                with self.assertRaisesRegex(ValueError, "output exceeds"):
                    builder.run([sys.executable, "-c", "print('x'*100)"], capture=True)

    def test_sigterm_cleans_process_group_and_unpublished_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            args, output, installed = job_fixture(root)
            ready, survived = root / "ready", root / "survived"
            descendant = "import pathlib,time;pathlib.Path(" + repr(str(ready)) + ").touch();time.sleep(1);pathlib.Path(" + repr(str(survived)) + ").touch()"
            child = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(descendant) + "]);time.sleep(10)"
            code = f'''
import importlib.util,sys
from pathlib import Path
from types import SimpleNamespace
spec=importlib.util.spec_from_file_location('builder',{str(SOURCE)!r})
builder=importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
builder.sys.platform='linux'
builder.os.geteuid=lambda:1000
builder.shutil.disk_usage=lambda path:SimpleNamespace(free=20*1024**3)
builder.toolchain_state=lambda:('fixture gcc',{installed!r})
def source(args,staging):
    path=staging/'kernel.tar'
    path.write_bytes(b'fixture archive')
    return path,1700000000
builder.source_archive=source
builder.build_selftests=lambda *args, **kwargs:builder.run([sys.executable,'-c',{child!r}],timeout=10)
args=SimpleNamespace(timeout=60,jobs=2,selftest_spec=Path({str(SPEC)!r}),runtime_bundle=Path({str(args.runtime_bundle)!r}),
    toolchain_metadata=Path({str(args.toolchain_metadata)!r}),
    debian_snapshot={builder.DEFAULT_SNAPSHOT!r},kernel_revision={'c'*40!r})
try:
    builder.build_in_job(args,Path({str(output)!r}))
except InterruptedError:
    sys.exit(73)
'''
            process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 5
                while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(ready.exists(), "fake compiler did not start")
                process.send_signal(signal.SIGTERM)
                _stdout, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 73, stderr)
                time.sleep(1.1)
                self.assertFalse(survived.exists(), "compiler descendant survived cancellation")
                self.assertEqual(list(output.iterdir()), [])
                self.assertEqual(list(root.glob("fone-nightly-build-*")), [])
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)

    def test_source_export_uses_requested_commit_not_dirty_working_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, staging = root / "source", root / "staging"
            source.mkdir()
            staging.mkdir()
            env = {**os.environ, "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                   "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
            def git(*args):
                return subprocess.run(["git", "-C", source, *args], check=True, env=env,
                                      capture_output=True, text=True).stdout.strip()
            git("init", "-q")
            (source / "selected.c").write_text("committed\n")
            git("add", "selected.c")
            git("-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
            selected = git("rev-parse", "HEAD")
            (source / "selected.c").write_text("uncommitted\n")
            args = type("Args", (), {"kernel_archive": None, "kernel_source": source,
                                     "kernel_revision": selected})()
            archive, _ = builder.source_archive(args, staging)
            with builder.tarfile.open(archive) as contents:
                self.assertEqual(contents.extractfile("selected.c").read(), b"committed\n")
            self.assertEqual((source / "selected.c").read_text(), "uncommitted\n")
