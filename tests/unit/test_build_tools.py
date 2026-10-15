"""Offline checks for the tool artifact contract; no Docker or DUT needed."""
import importlib.util
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest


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


class BuildToolsTests(unittest.TestCase):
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

    def test_wrapper_preserves_arguments_spaces_and_failure_status(self):
        with tempfile.TemporaryDirectory(prefix="tool bundle ") as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            (root / "lib").mkdir()
            loader = root / "lib/ld-linux-aarch64.so.1"
            loader.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\nexit 37\n")
            loader.chmod(0o755)
            entry = root / "bin/fio"
            entry.write_text(builder.wrapper("fio"))
            entry.chmod(0o755)
            result = subprocess.run([entry, "--name=some test", "$(false)"],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 37)
            self.assertEqual(result.stdout.splitlines(), [
                "--inhibit-cache", "--library-path", str(root / "lib"),
                str(root / "libexec/fio"), "--name=some test", "$(false)",
            ])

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
