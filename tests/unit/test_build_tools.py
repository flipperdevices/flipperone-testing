"""Offline checks for the tool artifact contract; no Docker or DUT needed."""
import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock


SOURCE = Path(__file__).resolve().parents[2] / "nightly/build_tools.py"
SPEC = importlib.util.spec_from_file_location("nightly_build_tools", SOURCE)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def elf(machine=183, segments=()):
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", header, 18, machine)
    struct.pack_into("<Q", header, 32, 64)
    struct.pack_into("<HH", header, 54, 56, len(segments))
    return bytes(header) + b"".join(struct.pack("<I", segment) + bytes(52) for segment in segments)


def fake_selftests(root, marker=b"old"):
    values = []
    for name in builder.SELFTESTS:
        path = root / "selftests" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(elf() + marker)
        path.chmod(0o755)
        values.append({"id": name.replace("/", ":"), "path": "selftests/" + name,
                       "sha256": builder.sha256(path), "architecture": "aarch64", "static": True})
    return values


def fake_bundle(root, runtime_only=False):
    root.mkdir()
    tests = [] if runtime_only else fake_selftests(root)
    for name in ("bin", "lib", "libexec", "packages", "licenses"):
        (root / name).mkdir()
    (root / "lib/ld-linux-aarch64.so.1").write_bytes(elf(segments=(2,)))
    (root / "lib/ld-linux-aarch64.so.1").chmod(0o755)
    tools = []
    for name in builder.TOOLS:
        entry = root / "bin" / name
        entry.write_text('#!/bin/sh\nexit 0\n')
        entry.chmod(0o755)
        binary = root / "libexec" / name
        binary.write_bytes(elf(segments=(3,)))
        binary.chmod(0o755)
        tools.append({"name": name, "version": "1.2.3", "path": "bin/" + name,
                      "binary": "libexec/" + name, "sha256": builder.sha256(binary)})
    package = root / "packages/runtime.deb"
    package.write_bytes(b"fixture package")
    (root / "licenses/runtime.copyright").write_text("Fixture license\n")
    packages = [{"name": "runtime", "version": "1.2.3", "architecture": "arm64",
                 "path": "packages/runtime.deb", "sha256": builder.sha256(package)}]
    builder.finish_bundle(root, {"source_date_epoch": 1700000000, "kernel_revision": "a" * 40,
        "debian_snapshot": builder.DEFAULT_SNAPSHOT, **({"kind": "fo-workload-runtime"} if runtime_only else {})}, tests, tools, packages, "fixture gcc", "fixture\t1\tamd64\n")
    return builder.verify_bundle(root, runtime_only=runtime_only)[0]


def job_fixture(root):
    runtime = root / "runtime"
    fake_bundle(runtime, runtime_only=True)
    metadata = root / "toolchain.json"
    installed = "fixture\t1\tamd64\n"
    metadata.write_text(json.dumps({"schema": 1, "debian_snapshot": builder.DEFAULT_SNAPSHOT,
        "role": "builder", "target_architecture": "aarch64", "base_image_id": "sha256:" + "b" * 64,
        "compiler": "fixture gcc", "builder_packages_sha256": hashlib.sha256(installed.encode()).hexdigest(),
        "workload_manifest_sha256": builder.sha256(runtime / "manifest.json"),
        "workload_checksums_sha256": builder.sha256(runtime / "SHA256SUMS")}))
    output = root / "output"
    output.mkdir()
    args = SimpleNamespace(timeout=60, jobs=2, runtime_bundle=runtime, toolchain_metadata=metadata,
        debian_snapshot=builder.DEFAULT_SNAPSHOT, kernel_revision="c" * 40)
    return args, output, installed


def source_fixture(_args, staging):
    archive = staging / "kernel.tar"
    archive.write_bytes(b"fixture source archive")
    return archive, 1700000000


def prepared_full_fixture(root):
    args, full, installed = job_fixture(root)
    original, sums = builder.verify_bundle(args.runtime_bundle, runtime_only=True)
    builder.copy_members(args.runtime_bundle, full, sums)
    tests = fake_selftests(full, b"new selected commit")
    shutil.copy2(args.runtime_bundle / "manifest.json", full / "runtime-provenance.json")
    shutil.copy2(args.toolchain_metadata, full / "toolchain-provenance.json")
    details = {"source_date_epoch": 1700000000, "kernel_revision": "c" * 40,
        "debian_snapshot": builder.DEFAULT_SNAPSHOT, "build_mode": "unprivileged-job",
        "runtime_source_manifest_sha256": builder.sha256(args.runtime_bundle / "manifest.json"),
        "runtime_source_checksums_sha256": builder.sha256(args.runtime_bundle / "SHA256SUMS"),
        "builder_toolchain_sha256": builder.sha256(args.toolchain_metadata)}
    builder.finish_bundle(full, details, tests, original["tools"], original["packages"], "fixture gcc", installed)
    builder.verify_bundle(full)
    return args.runtime_bundle, full


class BuildToolsTests(unittest.TestCase):
    def test_source_fetch_retries_transport_failure_for_the_same_commit(self):
        commit = "a" * 40
        with mock.patch.object(builder, "run", side_effect=[
                subprocess.CalledProcessError(128, "git"), None]) as command, \
             mock.patch.object(builder.time, "sleep"):
            builder.fetch_source(Path("source.git"), commit, {})
        self.assertEqual(command.call_count, 2)
        for call in command.call_args_list:
            self.assertEqual(call.args[0][-1], commit)

    def test_source_fetch_limits_retries_and_keeps_the_original_budget(self):
        for exhausted in (False, True):
            clock = [0]
            def fail(*_args, **_kwargs):
                if exhausted:
                    clock[0] += 590
                raise subprocess.CalledProcessError(128, "git")
            def sleep(seconds):
                clock[0] += seconds
            with self.subTest(exhausted=exhausted), \
                 mock.patch.object(builder, "run", side_effect=fail) as command, \
                 mock.patch.object(builder.time, "monotonic", side_effect=lambda: clock[0]), \
                 mock.patch.object(builder.time, "sleep", side_effect=sleep):
                with self.assertRaises(subprocess.CalledProcessError):
                    builder.fetch_source(Path("source.git"), "a" * 40, {})
            self.assertEqual(command.call_count, 2 if exhausted else 3)
            self.assertEqual(command.call_args_list[0].kwargs["timeout"], 600)
            self.assertLess(command.call_args_list[1].kwargs["timeout"], 600)

    def test_source_size_or_integrity_errors_are_not_retried(self):
        with mock.patch.object(builder, "run", side_effect=ValueError("source byte limit")) as command, \
             mock.patch.object(builder.time, "sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "source byte limit"):
                builder.fetch_source(Path("source.git"), "a" * 40, {})
        self.assertEqual(command.call_count, 1)
        sleep.assert_not_called()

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
                             builder.PREPARED_FILES | {"SHA256SUMS"})
            self.assertFalse(any((compact / name).exists() for name in builder.RUNTIME_PREFIXES))
            full_manifest, full_sums = builder.verify_bundle(full)
            result_manifest, result_sums = builder.verify_bundle(assembled)
            self.assertEqual(result_manifest, full_manifest)
            self.assertEqual(result_sums, full_sums)
            self.assertEqual((full / "SHA256SUMS").read_bytes(), (assembled / "SHA256SUMS").read_bytes())
            for name in full_sums:
                self.assertEqual((full / name).read_bytes(), (assembled / name).read_bytes())
                self.assertEqual((full / name).stat().st_mode & 0o777, (assembled / name).stat().st_mode & 0o777)

    def test_compact_assembly_rejects_runtime_identity_mismatch_or_file_corruption(self):
        for changed in ("manifest.json", "SHA256SUMS", "packages/runtime.deb"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                runtime, full = prepared_full_fixture(root)
                compact, assembled = root / "compact", root / "assembled"
                compact.mkdir()
                assembled.mkdir()
                builder.pack_prepared(full, compact)
                with (runtime / changed).open("ab") as stream:
                    stream.write(b"altered")
                with self.assertRaisesRegex(ValueError, "runtime does not match|checksum mismatch"):
                    builder.assemble_prepared(compact, runtime, assembled)
                self.assertEqual(list(assembled.iterdir()), [])

    def test_compact_assembly_rejects_tamper_unsafe_entries_and_missing_evidence(self):
        for kind in ("selftest", "missing", "symlink", "extra", "oversized", "lost-mode"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                runtime, full = prepared_full_fixture(root)
                compact, assembled = root / "compact", root / "assembled"
                compact.mkdir()
                assembled.mkdir()
                builder.pack_prepared(full, compact)
                if kind == "selftest":
                    (compact / "selftests/rseq/basic_test").write_bytes(b"corrupt")
                elif kind == "missing":
                    (compact / "toolchain-provenance.json").unlink()
                elif kind == "symlink":
                    (compact / "selftests/rseq/basic_test").unlink()
                    (compact / "selftests/rseq/basic_test").symlink_to(full / "selftests/rseq/basic_test")
                elif kind == "extra":
                    (compact / "unexpected").write_text("unexpected")
                elif kind == "lost-mode":
                    (compact / "selftests/rseq/basic_test").chmod(0o644)
                with mock.patch.object(builder, "MAX_PREPARED_BYTES", 1 if kind == "oversized" else 64 * 1024**2):
                    with self.assertRaises(ValueError):
                        builder.assemble_prepared(compact, runtime, assembled)
                self.assertEqual(list(assembled.iterdir()), [])

    def test_compact_assembly_failure_discards_staging_and_keeps_output_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            runtime, full = prepared_full_fixture(root)
            compact, assembled = root / "compact", root / "assembled"
            compact.mkdir()
            assembled.mkdir()
            builder.pack_prepared(full, compact)
            copy = builder.copy_members
            def fail_runtime(source, destination, names):
                copy(source, destination, names)
                if source == runtime:
                    raise OSError("injected copy failure")
            with mock.patch.object(builder, "copy_members", side_effect=fail_runtime):
                with self.assertRaisesRegex(OSError, "injected"):
                    builder.assemble_prepared(compact, runtime, assembled)
            self.assertEqual(list(assembled.iterdir()), [])
            self.assertEqual(list(root.glob("fo-nightly-assemble-*")), [])

    def test_verified_bundle_detects_corruption_unlisted_files_links_and_lost_modes(self):
        for kind in ("corrupt", "unlisted", "link", "mode", "members", "bytes"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "tools"
                fake_bundle(root)
                if kind == "corrupt":
                    (root / "packages/runtime.deb").write_bytes(b"changed")
                elif kind == "unlisted":
                    (root / "unexpected").write_text("unexpected")
                elif kind == "link":
                    (root / "licenses/link").symlink_to("runtime.copyright")
                elif kind == "mode":
                    (root / "selftests/rseq/basic_test").chmod(0o644)
                with mock.patch.object(builder, "MAX_BUNDLE_MEMBERS", 1 if kind == "members" else 10000), \
                     mock.patch.object(builder, "MAX_RUNTIME_BYTES", 1 if kind == "bytes" else 2 * 1024**3):
                    with self.assertRaises(ValueError):
                        builder.verify_bundle(root)

    def test_checksums_cannot_reference_paths_outside_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "tools"
            fake_bundle(root)
            (root / "SHA256SUMS").write_text("0" * 64 + "  ../outside\n")
            with self.assertRaisesRegex(ValueError, "unsafe"):
                builder.verify_bundle(root)

    def test_source_extraction_rejects_unsafe_entries_and_limits(self):
        for kind in ("traversal", "external-link", "hardlink", "duplicate", "bytes", "members"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, archive = root / "source", root / "kernel.tar"
                source.mkdir()
                with tarfile.open(archive, "w") as tar:
                    item = tarfile.TarInfo("../outside" if kind == "traversal" else "file")
                    if kind == "external-link":
                        item.type, item.linkname = tarfile.SYMTYPE, "../../outside"
                    elif kind == "hardlink":
                        item.type, item.linkname = tarfile.LNKTYPE, "other"
                    else:
                        item.size = 2
                    tar.addfile(item, io.BytesIO(b"ok") if item.isfile() else None)
                    if kind == "duplicate":
                        other = tarfile.TarInfo("./file")
                        tar.addfile(other)
                with mock.patch.object(builder, "MAX_SOURCE_ARCHIVE", 1 if kind == "bytes" else 10000), \
                     mock.patch.object(builder, "MAX_SOURCE_MEMBERS", 0 if kind == "members" else 100):
                    with self.assertRaises((ValueError, tarfile.TarError)):
                        builder.extract_source(archive, source)
                self.assertFalse((root / "outside").exists())

    def test_source_extraction_preserves_safe_internal_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with tarfile.open(root / "kernel.tar", "w") as tar:
                item = tarfile.TarInfo("file")
                item.size = 2
                tar.addfile(item, io.BytesIO(b"ok"))
                link = tarfile.TarInfo("link")
                link.type, link.linkname = tarfile.SYMTYPE, "file"
                tar.addfile(link)
            builder.extract_source(root / "kernel.tar", root / "source")
            self.assertEqual((root / "source/link").read_bytes(), b"ok")

    def test_in_job_rebuilds_selected_selftests_and_reuses_verified_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            args, output, installed = job_fixture(Path(directory).resolve())
            def build(root, archive, work, jobs):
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
            self.assertEqual(len(manifest["selftests"]), 4)
            self.assertEqual((output / "selftests/rseq/basic_test").read_bytes(), elf() + b"new")
            self.assertEqual((output / "packages/runtime.deb").read_bytes(), b"fixture package")
            self.assertEqual((output / "bin/fio").stat().st_mode & 0o777, 0o755)
            self.assertIn("runtime-provenance.json", sums)
            self.assertIn("toolchain-provenance.json", sums)
            self.assertIsNone(builder.DEADLINE)
            self.assertEqual(list(output.parent.glob("fo-nightly-build-*")), [])


    def test_job_rejects_an_incompatible_generic_builder_before_downloading_sources(self):
        for changes in ({'role': 'runtime'}, {'target_architecture': 'x86_64'},
                        {'debian_snapshot': '20260901T000000Z'}, {'base_image_id': 'mutable-tag'},
                        {'workload_manifest_sha256': 'f'*64}, {'workload_checksums_sha256': 'f'*64}):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as directory:
                args, output, _ = job_fixture(Path(directory).resolve())
                metadata = json.loads(args.toolchain_metadata.read_text())
                args.toolchain_metadata.write_text(json.dumps({**metadata, **changes}))
                with mock.patch.object(builder.sys, 'platform', 'linux'), \
                     mock.patch.object(builder.os, 'geteuid', return_value=1000), \
                     mock.patch.object(builder, 'source_archive') as source:
                    with self.assertRaisesRegex(ValueError, 'builder metadata'):
                        builder.build_in_job(args, output)
                source.assert_not_called()
                self.assertEqual(list(output.iterdir()), [])

    def test_missing_image_workloads_fail_without_downloading_dependencies_or_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            args, output, _ = job_fixture(Path(directory).resolve())
            args.runtime_bundle = None
            with mock.patch.object(builder.sys, 'platform', 'linux'), \
                 mock.patch.object(builder.os, 'geteuid', return_value=1000), \
                 mock.patch.object(builder, 'WORKLOAD_RUNTIME', output.parent / 'missing-runtime'), \
                 mock.patch.object(builder, 'source_archive') as source, \
                 mock.patch.object(builder, 'run', side_effect=AssertionError('unexpected dependency download')):
                with self.assertRaisesRegex(ValueError, 'checksum list'):
                    builder.build_in_job(args, output)
            source.assert_not_called()
            self.assertEqual(list(output.iterdir()), [])

    def test_image_workload_runtime_must_not_include_precompiled_kernel_tests(self):
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / 'bundle'
            fake_bundle(bundle)
            with self.assertRaisesRegex(ValueError, 'must not contain kernel selftests'):
                builder.verify_bundle(bundle, runtime_only=True)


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
            self.assertEqual(list(output.parent.glob("fo-nightly-build-*")), [])
            self.assertIsNone(builder.DEADLINE)

    def test_changed_toolchain_is_rejected_before_source_download(self):
        with tempfile.TemporaryDirectory() as directory:
            args, output, _installed = job_fixture(Path(directory).resolve())
            with mock.patch.object(builder.sys, "platform", "linux"), \
                 mock.patch.object(builder.os, "geteuid", return_value=1000), \
                 mock.patch.object(builder, "toolchain_state", return_value=("fixture gcc", "changed")), \
                 mock.patch.object(builder, "source_archive") as source:
                with self.assertRaisesRegex(ValueError, "installed builder packages differ"):
                    builder.build_in_job(args, output)
                source.assert_not_called()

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
builder.build_selftests=lambda *args:builder.run([sys.executable,'-c',{child!r}],timeout=10)
args=SimpleNamespace(timeout=60,jobs=2,runtime_bundle=Path({str(args.runtime_bundle)!r}),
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
                self.assertEqual(list(root.glob("fo-nightly-build-*")), [])
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)

    def test_architecture_and_dynamic_loader_are_checked_without_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "test"
            binary.write_bytes(elf())
            self.assertEqual(builder.elf_info(binary), {"architecture": "aarch64", "static": True})
            binary.write_bytes(elf(segments=(3,)))
            self.assertFalse(builder.elf_info(binary)["static"])
            binary.write_bytes(elf(machine=62))
            with self.assertRaisesRegex(ValueError, "not AArch64"):
                builder.elf_info(binary)

    def test_truncated_elf_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "test"
            binary.write_bytes(elf(segments=(1,))[:64])
            with self.assertRaisesRegex(ValueError, "truncated ELF"):
                builder.elf_info(binary)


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


if __name__ == "__main__":
    unittest.main()
