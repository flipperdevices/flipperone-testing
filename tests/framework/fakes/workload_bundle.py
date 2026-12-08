"""Offline checks for the tool artifact contract; no Docker or DUT needed."""
from tests.product.compute.selftests import SELFTESTS, SPEC as SELFTEST_SPEC
import importlib.util
import hashlib
import json
from pathlib import Path
import shutil
import struct
from types import SimpleNamespace


SOURCE = Path(__file__).resolve().parents[3] / "src/fone_testing/infrastructure/builds/workloads.py"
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
    for name in SELFTESTS:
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
    args = SimpleNamespace(timeout=60, jobs=2, selftest_spec=SELFTEST_SPEC, runtime_bundle=runtime, toolchain_metadata=metadata,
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
