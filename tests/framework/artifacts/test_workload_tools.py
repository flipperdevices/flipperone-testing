import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock
from tests.framework.fakes.workload_bundle import (
    builder, elf, fake_bundle, job_fixture, prepared_full_fixture,
)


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
            self.assertEqual(list(root.glob("fone-nightly-assemble-*")), [])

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
