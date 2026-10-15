#!/usr/bin/env python3
"""Build the nightly's AArch64 tools without accessing a DUT.

Run on a Linux Docker host before acquiring the hardware lease. The source is
an immutable Git commit, never the working tree (which may be on case-folding
APFS). Outputs are four static selftests, staged Debian tools and their shared
libraries, package archives, hashes, and replayable build provenance.

Example:
  python3 nightly/build_tools.py --kernel-revision <40-hex-commit> --output tools

Use --kernel-source /path/to/git/repo to avoid fetching, or --kernel-archive a
plain `git archive --format=tar COMMIT` transferred from another machine. Both
forms still require --kernel-revision. No selftest is executed by this builder.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import uuid


REPOSITORY = "https://github.com/flipperdevices/flipper-linux-kernel.git"
DEFAULT_IMAGE = "python:3.13-slim-trixie"
DEFAULT_SNAPSHOT = "20261001T000000Z"
SELFTESTS = (
    "pidfd/pidfd_open_test",
    "membarrier/membarrier_test_single_thread",
    "membarrier/membarrier_test_multi_thread",
    "rseq/basic_test",
)
TOOLS = ("stress-ng", "memtester", "fio", "iperf3")
BUILD_PACKAGES = (
    "gcc-aarch64-linux-gnu", "libc6-dev-arm64-cross", "binutils-aarch64-linux-gnu",
    "build-essential", "make", "rsync", "bc", "flex", "bison",
    "ca-certificates", "xz-utils", "zstd", "file",
)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def revision(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise argparse.ArgumentTypeError("kernel revision must be a full lowercase 40-hex commit")
    return value


def snapshot(value: str) -> str:
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", value):
        raise argparse.ArgumentTypeError("snapshot must be YYYYMMDDTHHMMSSZ")
    return value


def run(argv, *, timeout=600, capture=False, **kwargs):
    print("+ " + " ".join(str(arg) for arg in argv), flush=True)
    return subprocess.run([str(arg) for arg in argv], check=True, timeout=timeout,
                          stdout=subprocess.PIPE if capture else kwargs.pop("stdout", None),
                          text=capture, **kwargs)


def elf_info(path: Path) -> dict:
    """Check architecture and static linking without executing foreign code."""
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:6] != b"\x7fELF\x02\x01":
            raise ValueError(f"not a little-endian ELF64 file: {path}")
        machine = struct.unpack_from("<H", header, 18)[0]
        if machine != 183:
            raise ValueError(f"not AArch64 (ELF machine {machine}): {path}")
        offset = struct.unpack_from("<Q", header, 32)[0]
        entry_size, count = struct.unpack_from("<HH", header, 54)
        if count and entry_size < 56:
            raise ValueError(f"invalid ELF program header size: {path}")
        segment_types = []
        for index in range(count):
            stream.seek(offset + index * entry_size)
            item = stream.read(4)
            if len(item) != 4:
                raise ValueError(f"truncated ELF program header: {path}")
            segment_types.append(struct.unpack("<I", item)[0])
    return {"architecture": "aarch64", "static": not ({2, 3} & set(segment_types))}


def source_archive(args, staging: Path) -> tuple[Path, int]:
    archive = staging / "kernel.tar"
    if args.kernel_archive:
        shutil.copyfile(args.kernel_archive, archive)
    else:
        repo = args.kernel_source
        if repo is None:
            repo = staging / "source.git"
            run(["git", "init", "--bare", repo])
            run(["git", "-C", repo, "fetch", "--depth=1", REPOSITORY,
                 args.kernel_revision], timeout=600)
        found = run(["git", "-C", repo, "rev-parse", args.kernel_revision + "^{commit}"],
                    capture=True).stdout.strip()
        if found != args.kernel_revision:
            raise ValueError("source does not resolve to the requested kernel commit")
        with archive.open("wb") as output:
            run(["git", "-C", repo, "archive", "--format=tar", args.kernel_revision],
                stdout=output)
    with archive.open("rb") as input_stream:
        found = run(["git", "get-tar-commit-id"], stdin=input_stream, capture=True).stdout.strip()
    if found != args.kernel_revision:
        raise ValueError("archive is not a git archive of the requested kernel commit")
    with tarfile.open(archive, "r:") as source:
        first = source.next()
        if first is None:
            raise ValueError("empty kernel archive")
        epoch = int(first.mtime)
    return archive, epoch


def wrapper(name: str) -> str:
    if name not in TOOLS:
        raise ValueError("unknown runtime tool")
    return f'''#!/bin/sh
set -eu
tool_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
exec "$tool_root/lib/ld-linux-aarch64.so.1" --inhibit-cache \\
  --library-path "$tool_root/lib" "$tool_root/libexec/{name}" "$@"
'''


def configure_apt(stamp: str):
    # Only the disposable container's repositories are changed. Archive Release
    # signatures remain mandatory; expired metadata is expected for a snapshot.
    sources = Path("/etc/apt/sources.list.d")
    for item in list(sources.glob("*.list")) + list(sources.glob("*.sources")):
        item.unlink()
    Path("/etc/apt/sources.list").write_text(
        f"deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/{stamp}/ trixie main\n")
    Path("/etc/apt/apt.conf.d/99-nightly").write_text(
        'Acquire::Retries "2";\nAcquire::http::Timeout "30";\n'
        'Acquire::https::Timeout "30";\nAPT::Install-Recommends "false";\n')
    run(["apt-get", "update"], timeout=360)
    run(["apt-get", "install", "-y", "--no-install-recommends", *BUILD_PACKAGES], timeout=600)


def build_selftests(output: Path):
    source = Path("/build/kernel")
    source.mkdir(parents=True)
    with tarfile.open("/input/kernel.tar", "r:") as archive:
        archive.extractall(source, filter="data")
    run(["make", "-C", source, "-j4", "ARCH=arm64", "headers_install",
         "INSTALL_HDR_PATH=/build/headers"], timeout=300)
    flags = "-O2 -g0 -ffile-prefix-map=/build/kernel=kernel -fdebug-prefix-map=/build=build"
    common = ["ARCH=arm64", "CROSS_COMPILE=aarch64-linux-gnu-",
              "KHDR_INCLUDES=-isystem /build/headers/include", "USERCFLAGS=" + flags,
              "USERLDFLAGS=-static -Wl,--build-id=sha1"]
    for item in SELFTESTS[:3]:
        group, name = item.split("/")
        build_dir = Path("/build/selftests") / group
        build_dir.mkdir(parents=True, exist_ok=True)
        run(["make", "-C", source / "tools/testing/selftests" / group,
             *common, "OUTPUT=" + str(build_dir), build_dir / name], timeout=180)
        destination = output / "selftests" / item
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build_dir / name, destination)
    # Upstream's rseq Makefile links librseq.so and also builds unrelated tests.
    # Link its unmodified basic_test.c + rseq.c statically instead. Both files,
    # all headers and the UAPI headers come from the exact selected Git commit.
    rseq = source / "tools/testing/selftests/rseq"
    target = output / "selftests/rseq/basic_test"
    target.parent.mkdir(parents=True, exist_ok=True)
    run(["aarch64-linux-gnu-gcc", *flags.split(), "-static", "-Wl,--build-id=sha1",
         "-pthread", "-I" + str(rseq), "-I" + str(source / "tools/testing/selftests"),
         "-I" + str(source / "tools/include"), "-I" + str(source / "tools/arch/arm64/include"),
         "-isystem", "/build/headers/include", rseq / "basic_test.c", rseq / "rseq.c",
         "-ldl", "-o", target], timeout=180)
    result = []
    for item in SELFTESTS:
        path = output / "selftests" / item
        info = elf_info(path)
        if not info["static"]:
            raise ValueError(f"selftest has runtime dynamic dependencies: {item}")
        result.append({"id": item.replace("/", ":"), "path": "selftests/" + item,
                       "sha256": sha256(path), **info})
    return result


def dynamic_entries(path: Path) -> tuple[str | None, list[str]]:
    text = run(["aarch64-linux-gnu-readelf", "--dynamic", path], capture=True).stdout
    soname = re.findall(r"\(SONAME\).*?\[([^]]+)\]", text)
    needed = re.findall(r"\(NEEDED\).*?\[([^]]+)\]", text)
    return soname[0] if soname else None, needed


def stage_runtime_tools(output: Path):
    # Empty dpkg status gives apt a clean arm64 dependency solve, rather than
    # treating the builder's installed amd64 libraries as runtime dependencies.
    archives = output / "packages"
    archives.mkdir()
    (archives / "partial").mkdir()
    apt = ["apt-get", "-o", "APT::Architecture=arm64", "-o", "Dir::State::status=/dev/null",
           "-o", "Dir::Cache::archives=" + str(archives)]
    run([*apt, "update"], timeout=360)
    run([*apt, "install", "-y", "--download-only", "--no-install-recommends", *TOOLS], timeout=600)
    package_info = []
    rootfs = Path("/build/runtime-rootfs")
    rootfs.mkdir()
    for package in sorted(archives.glob("*.deb")):
        info = run(["dpkg-deb", "-f", package, "Package", "Version", "Architecture"],
                   capture=True).stdout
        fields = dict(line.split(": ", 1) for line in info.splitlines())
        if fields.get("Architecture") not in ("arm64", "all"):
            raise ValueError(f"wrong package architecture: {info}")
        package_info.append({"name": fields["Package"], "version": fields["Version"],
                             "architecture": fields["Architecture"],
                             "path": "packages/" + package.name, "sha256": sha256(package)})
        run(["dpkg-deb", "--extract", package, rootfs])
    shutil.rmtree(archives / "partial")
    (archives / "lock").unlink(missing_ok=True)
    for directory in ("bin", "lib", "libexec", "licenses"):
        (output / directory).mkdir()
    # Copy actual library files by SONAME. This avoids requiring dpkg postinst,
    # ldconfig, absolute package symlinks or /etc/alternatives on the DUT.
    dependencies = {}
    for path in sorted(rootfs.rglob("*")):
        if path.is_symlink() or not path.is_file() or ".so" not in path.name:
            continue
        try:
            elf_info(path)
        except ValueError:
            continue
        soname, needed = dynamic_entries(path)
        if not soname:
            continue
        if Path(soname).name != soname:
            raise ValueError("invalid library SONAME")
        target = output / "lib" / soname
        if target.exists() and sha256(target) != sha256(path):
            raise ValueError(f"ambiguous shared library {soname}")
        shutil.copy2(path, target)
        dependencies[soname] = needed
    loader = output / "lib/ld-linux-aarch64.so.1"
    if not loader.is_file():
        raise ValueError("arm64 glibc loader missing from package closure")
    tools = []
    versions = {p["name"]: p["version"] for p in package_info}
    for name in TOOLS:
        matches = [p for prefix in ("usr/bin", "usr/sbin", "bin", "sbin")
                   if (p := rootfs / prefix / name).is_file() and not p.is_symlink()]
        if len(matches) != 1:
            raise ValueError(f"expected one packaged executable for {name}: {matches}")
        binary = output / "libexec" / name
        shutil.copy2(matches[0], binary)
        info = elf_info(binary)
        _, needed = dynamic_entries(binary)
        dependencies["tool:" + name] = needed
        entry = output / "bin" / name
        entry.write_text(wrapper(name))
        entry.chmod(0o755)
        tools.append({"name": name, "version": versions[name], "path": "bin/" + name,
                      "binary": "libexec/" + name, "sha256": sha256(binary), **info})
    missing = {name: [lib for lib in needed if not (output / "lib" / lib).is_file()]
               for name, needed in dependencies.items()}
    missing = {name: libs for name, libs in missing.items() if libs}
    if missing:
        raise ValueError(f"incomplete shared library closure: {missing}")
    for package in package_info:
        copyright_file = rootfs / "usr/share/doc" / package["name"] / "copyright"
        if copyright_file.is_file():
            shutil.copyfile(copyright_file, output / "licenses" / (package["name"] + ".copyright"))
    return tools, package_info


def build_inside():
    output = Path("/out")
    details = json.loads(Path("/input/provenance.json").read_text())
    os.environ.update(DEBIAN_FRONTEND="noninteractive", LC_ALL="C", TZ="UTC",
                      SOURCE_DATE_EPOCH=str(details["source_date_epoch"]))
    configure_apt(details["debian_snapshot"])
    selftests = build_selftests(output)
    tools, packages = stage_runtime_tools(output)
    compiler = run(["aarch64-linux-gnu-gcc", "--version"], capture=True).stdout.splitlines()[0]
    installed = run(["dpkg-query", "-W", "-f=${Package}\t${Version}\t${Architecture}\n"],
                    capture=True).stdout
    (output / "builder-packages.tsv").write_text(installed)
    (output / "manifest.json").write_text(json.dumps({
        "schema": 1, **details, "architecture": "aarch64", "compiler": compiler,
        "selftests": selftests, "tools": tools, "packages": packages,
        "runtime": "bin wrappers use the bundled glibc loader; no target package installation required",
        "validation": "ELF architecture/static-link and shared-library closure only; DUT execution required",
    }, indent=2) + "\n")
    for path in sorted(output.rglob("*")):
        if path.is_file() and path.name not in ("SHA256SUMS", "build.log"):
            os.utime(path, (details["source_date_epoch"], details["source_date_epoch"]))
    sums = [f"{sha256(path)}  {path.relative_to(output).as_posix()}\n"
            for path in sorted(output.rglob("*"))
            if path.is_file() and path.name not in ("SHA256SUMS", "build.log")]
    (output / "SHA256SUMS").write_text("".join(sums))
    uid, gid = int(os.environ["OUTPUT_UID"]), int(os.environ["OUTPUT_GID"])
    for path in output.rglob("*"):
        os.chown(path, uid, gid, follow_symlinks=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel-revision", type=revision, required=True)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--kernel-source", type=Path, help="Git repository; only committed objects are read")
    source.add_argument("--kernel-archive", type=Path, help="plain git archive tar with embedded commit ID")
    parser.add_argument("--output", type=Path, required=True, help="new or empty output directory")
    parser.add_argument("--builder-image", default=DEFAULT_IMAGE,
                        help="Debian trixie image with python3; digest may be supplied for replay")
    parser.add_argument("--debian-snapshot", type=snapshot, default=DEFAULT_SNAPSHOT)
    parser.add_argument("--timeout", type=int, default=1800, help="maximum Docker build seconds")
    args = parser.parse_args(argv)
    if args.timeout < 60 or args.timeout > 7200:
        parser.error("--timeout must be between 60 and 7200 seconds")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error("output directory must be empty; refusing to mix different builds")
    if "," in str(output):
        parser.error("output path cannot contain a comma (Docker bind-mount syntax)")
    with tempfile.TemporaryDirectory(prefix="fo-nightly-tools-") as directory:
        staging = Path(directory)
        archive, epoch = source_archive(args, staging)
        run(["docker", "pull", "--platform=linux/amd64", args.builder_image], timeout=600)
        inspected = json.loads(run(["docker", "image", "inspect", args.builder_image], capture=True).stdout)[0]
        digests = inspected.get("RepoDigests") or []
        if not digests:
            raise ValueError("builder image must have a repository digest for replay")
        if inspected.get("Architecture") != "amd64":
            raise ValueError("builder image must be linux/amd64")
        details = {"kernel_repository": REPOSITORY, "kernel_revision": args.kernel_revision,
                   "source_archive_sha256": sha256(archive), "source_date_epoch": epoch,
                   "builder_image": digests[0], "builder_image_id": inspected["Id"],
                   "builder_script_sha256": sha256(Path(__file__)),
                   "debian_snapshot": args.debian_snapshot}
        (staging / "provenance.json").write_text(json.dumps(details))
        shutil.copyfile(__file__, staging / "build_tools.py")
        name = "fo-nightly-builder-" + uuid.uuid4().hex[:12]
        command = ["docker", "run", "--rm", "--name", name, "--platform=linux/amd64",
                   "--cpus=4", "--memory=6g", "--pids-limit=512",
                   "--mount", f"type=bind,source={staging},target=/input,readonly",
                   "--mount", f"type=bind,source={output},target=/out",
                   "--env", f"OUTPUT_UID={os.getuid()}", "--env", f"OUTPUT_GID={os.getgid()}",
                   inspected["Id"], "python3", "-u", "/input/build_tools.py", "--inside-container"]
        try:
            with (output / "build.log").open("w") as log:
                print(f"Building tools; detailed output: {output / 'build.log'}", flush=True)
                run(command, timeout=args.timeout, stdout=log, stderr=subprocess.STDOUT)
        finally:
            subprocess.run(["docker", "rm", "--force", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
    if not (output / "manifest.json").is_file() or not (output / "SHA256SUMS").is_file():
        raise ValueError("builder did not produce a complete tool bundle")
    print(f"Tool bundle ready: {output}\nVerify with: (cd {output} && sha256sum -c SHA256SUMS)")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--inside-container"]:
            build_inside()
        else:
            main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"tool build failed: {error}", file=sys.stderr)
        sys.exit(1)
