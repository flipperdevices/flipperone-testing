#!/usr/bin/env python3
"""Build the nightly's AArch64 tools without accessing a DUT.

Run on a Linux Docker host, or with --in-job inside fo-lab's shared nonroot
fo-test:builder image, before qualification. The source is
an immutable Git commit, never the working tree (which may be on case-folding
APFS). Outputs are the selected static selftests, staged Debian tools and their shared
libraries, package archives, hashes, and replayable build provenance.

Example:
  python3 tools/build_workloads.py --kernel-revision <40-hex-commit> --output workload-tools

Use --kernel-source /path/to/git/repo to avoid fetching, or --kernel-archive a
plain `git archive --format=tar COMMIT` transferred from another machine. Both
forms still require --kernel-revision. No selftest is executed by this builder.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid


REPOSITORY = "https://github.com/flipperdevices/flipper-linux-kernel.git"
DEFAULT_IMAGE = "fo-test:builder"
BUILDER_METADATA = Path("/opt/fo-lab/toolchain.json")
WORKLOAD_RUNTIME = Path("/opt/fo-lab/workloads")
MAX_SOURCE_FETCH = 2 * 1024**3
MAX_SOURCE_ARCHIVE = 3 * 1024**3
MAX_SOURCE_MEMBERS = 200_000
MAX_RUNTIME_BYTES = 2 * 1024**3
MAX_BUNDLE_MEMBERS = 10_000
MAX_PREPARED_BYTES = 64 * 1024**2
RUNTIME_PREFIXES = {"bin", "lib", "libexec", "packages", "licenses"}
MAX_CAPTURE_BYTES = 16 * 1024**2
DEADLINE = None
TOOLS = ("stress-ng", "memtester", "fio", "iperf3")
PREPARED_METADATA = {"manifest.json", "runtime-provenance.json", "toolchain-provenance.json", "builder-packages.tsv"}


def selftest_paths(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 128:
        raise ValueError("selftest manifest must contain a bounded nonempty list")
    paths = [row.get("path") for row in rows if isinstance(row, dict)]
    if len(paths) != len(rows) or any(not isinstance(path, str) or not re.fullmatch(
            r"selftests/[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*", path) for path in paths):
        raise ValueError("invalid selftest binary path")
    if len(set(paths)) != len(paths):
        raise ValueError("duplicate selftest binary path")
    return set(paths)


def prepared_files(manifest):
    if not isinstance(manifest, dict):
        raise ValueError('invalid selftest bundle manifest')
    return PREPARED_METADATA | selftest_paths(manifest.get("selftests"))


def read_selftest_spec(path):
    if path is None or path.is_symlink() or path.stat().st_size > 64 * 1024:
        raise ValueError("select a bounded selftest build specification")
    rows = json.loads(path.read_text())
    if not isinstance(rows, list):
        raise ValueError("selftest specification must be a list")
    selftest_paths([{"path": "selftests/" + str(row.get("binary", ""))} for row in rows if isinstance(row, dict)])
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"binary", "sources"}:
            raise ValueError("unknown selftest build fields")
        if "sources" in row and (not isinstance(row["sources"], list) or not 1 <= len(row["sources"]) <= 16
                or any(not isinstance(name, str) or not re.fullmatch(
                    r"[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*\.c", name) for name in row["sources"])):
            raise ValueError("invalid static selftest C sources")
    return rows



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


def check_deadline():
    if DEADLINE is not None and time.monotonic() >= DEADLINE:
        raise TimeoutError("tool preparation exceeded its complete-operation budget")


def directory_bytes(root):
    total = 0
    for directory, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += (Path(directory) / name).lstat().st_size
            except FileNotFoundError:
                pass  # Git can rename temporary pack files while being watched.
    return total


def run(argv, *, timeout=600, capture=False, watch=None, **kwargs):
    """Bound commands and reap their process group on timeout/interruption."""
    print("+ " + " ".join(str(arg) for arg in argv), flush=True)
    check_deadline()
    stop = time.monotonic() + timeout
    if DEADLINE is not None:
        stop = min(stop, DEADLINE)
    command = [str(arg) for arg in argv]
    with tempfile.TemporaryFile() if capture else contextlib.nullcontext(None) as captured:
        process = subprocess.Popen(command, start_new_session=True,
            stdout=captured if capture else kwargs.pop("stdout", None), **kwargs)
        try:
            while process.poll() is None:
                if time.monotonic() >= stop:
                    raise subprocess.TimeoutExpired(command, timeout)
                if watch and directory_bytes(watch[0]) > watch[1]:
                    raise ValueError("source download/export exceeds its byte limit")
                if captured is not None and captured.tell() > MAX_CAPTURE_BYTES:
                    raise ValueError("build command output exceeds its byte limit")
                time.sleep(0.1)
            if watch and directory_bytes(watch[0]) > watch[1]:
                raise ValueError("source download/export exceeds its byte limit")
            text = None
            if captured is not None:
                captured.seek(0)
                body = captured.read(MAX_CAPTURE_BYTES + 1)
                if len(body) > MAX_CAPTURE_BYTES:
                    raise ValueError("build command output exceeds its byte limit")
                text = body.decode()
            if process.returncode:
                raise subprocess.CalledProcessError(process.returncode, command, output=text)
            return subprocess.CompletedProcess(command, process.returncode, stdout=text)
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)
            raise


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


def fetch_source(repo: Path, commit: str, env: dict):
    """Retry transient Git transport failures within one source-fetch budget."""
    stop = time.monotonic() + 600
    for attempt in range(3):
        check_deadline()
        remaining = stop - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("kernel source fetch exceeded its budget")
        try:
            run(["git", "-c", "http.lowSpeedLimit=1024", "-c", "http.lowSpeedTime=90",
                 "-C", repo, "fetch", "--depth=1", REPOSITORY, commit],
                timeout=remaining, env=env, watch=(repo, MAX_SOURCE_FETCH))
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            delay = 5 * (attempt + 1)
            check_deadline()
            if attempt == 2 or time.monotonic() + delay >= stop:
                raise
            print(f"kernel source fetch failed; retrying in {delay}s ({attempt + 2}/3)", flush=True)
            time.sleep(delay)


def source_archive(args, staging: Path) -> tuple[Path, int]:
    archive = staging / "kernel.tar"
    if args.kernel_archive:
        if not args.kernel_archive.is_file() or args.kernel_archive.stat().st_size > MAX_SOURCE_ARCHIVE:
            raise ValueError("kernel archive is absent or exceeds its byte limit")
        shutil.copyfile(args.kernel_archive, archive)
    else:
        repo = args.kernel_source
        if repo is None:
            repo = staging / "source.git"
            run(["git", "init", "--bare", repo])
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith("GIT_CONFIG_")}
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0")
            fetch_source(repo, args.kernel_revision, env)
        found = run(["git", "-C", repo, "rev-parse", args.kernel_revision + "^{commit}"],
                    capture=True).stdout.strip()
        if found != args.kernel_revision:
            raise ValueError("source does not resolve to the requested kernel commit")
        with archive.open("wb") as output:
            run(["git", "-C", repo, "archive", "--format=tar", args.kernel_revision],
                stdout=output, watch=(staging, MAX_SOURCE_FETCH + MAX_SOURCE_ARCHIVE))
    if archive.stat().st_size > MAX_SOURCE_ARCHIVE:
        raise ValueError("kernel archive exceeds its byte limit")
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


def extract_source(archive_path: Path, source: Path):
    """Accept bounded Git archives, including only safe internal source links."""
    total, names = 0, set()
    with tarfile.open(archive_path, "r:") as archive:
        for member in archive:
            check_deadline()
            path = PurePosixPath(member.name)
            name = path.as_posix()
            if (path.is_absolute() or ".." in path.parts or "\\" in member.name
                    or not path.parts or name in names or member.size < 0):
                raise ValueError("unsafe or duplicate kernel source path")
            names.add(name)
            total += member.size
            if len(names) > MAX_SOURCE_MEMBERS or total > MAX_SOURCE_ARCHIVE:
                raise ValueError("kernel source exceeds its member/byte limit")
            if not (member.isfile() or member.isdir() or member.issym()):
                raise ValueError("unsupported kernel source entry")
            # Python's data filter rejects external symlinks and traversal via
            # earlier archive entries. Kernel-internal relative links are valid.
            archive.extract(member, source, filter="data")


def build_selftests(output: Path, archive_path=Path("/input/kernel.tar"), work=Path("/build"), jobs=4, *, specification):
    source = work / "kernel"
    source.mkdir(parents=True)
    extract_source(archive_path, source)
    headers = work / "headers"
    run(["make", "-C", source, f"-j{jobs}", "ARCH=arm64", "headers_install",
         "INSTALL_HDR_PATH=" + str(headers)], timeout=300)
    flags = ["-O2", "-g0", f"-ffile-prefix-map={source}=kernel", f"-fdebug-prefix-map={work}=build"]
    common = ["ARCH=arm64", "CROSS_COMPILE=aarch64-linux-gnu-",
              "KHDR_INCLUDES=-isystem " + str(headers / "include"), "USERCFLAGS=" + " ".join(flags),
              "USERLDFLAGS=-static -Wl,--build-id=sha1"]
    tests_root = source / "tools/testing/selftests"
    result = []
    for entry in specification:
        item = entry["binary"]
        group, name = item.split("/")
        destination = output / "selftests" / item
        destination.parent.mkdir(parents=True, exist_ok=True)
        if "sources" in entry:
            # Some upstream Makefiles link shared libraries or build unrelated
            # targets. The selected recipe can link the original C files statically.
            sources = [tests_root / relative for relative in entry["sources"]]
            includes = list(dict.fromkeys([str(path.parent) for path in sources] + [str(tests_root)]))
            run(["aarch64-linux-gnu-gcc", *flags, "-static", "-Wl,--build-id=sha1", "-pthread",
                 *("-I" + name for name in includes), "-I" + str(source / "tools/include"),
                 "-I" + str(source / "tools/arch/arm64/include"), "-isystem", headers / "include",
                 *sources, "-ldl", "-o", destination], timeout=180)
        else:
            build_dir = work / "selftests" / group
            build_dir.mkdir(parents=True, exist_ok=True)
            run(["make", "-C", tests_root / group, *common,
                 "OUTPUT=" + str(build_dir), build_dir / name], timeout=180)
            shutil.copy2(build_dir / name, destination)
        info = elf_info(destination)
        if not info["static"]:
            raise ValueError(f"selftest has runtime dynamic dependencies: {item}")
        result.append({"id": item.replace("/", ":"), "path": "selftests/" + item,
                       "sha256": sha256(destination), **info})
    return result


def relative_file(name):
    if not isinstance(name, str):
        raise ValueError("unsafe tool bundle path")
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or ".." in path.parts
            or path.as_posix() != name or "\\" in name or any(ord(c) < 32 for c in name)):
        raise ValueError("unsafe tool bundle path")
    return Path(*path.parts)


def read_checksums(root: Path):
    sums = root / "SHA256SUMS"
    if not sums.is_file() or sums.is_symlink() or sums.stat().st_size > 2 * 1024**2:
        raise ValueError("missing or oversized tool checksum list")
    expected = {}
    for line in sums.read_text().splitlines():
        match = re.fullmatch(r"([a-f0-9]{64}) [ *](.+)", line)
        if match is None:
            raise ValueError("invalid tool checksum entry")
        digest, name = match.groups()
        relative_file(name)
        if name in expected or name in {"SHA256SUMS", "build.log"}:
            raise ValueError("duplicate or self-referential tool checksum entry")
        expected[name] = digest
    return expected


def verify_bundle(root: Path, *, runtime_only=False):
    """Validate the complete regular-file bundle before reuse or publication."""
    root = root.resolve()
    expected = read_checksums(root)
    actual, total = set(), 0
    # Include the root directory entry added by `tar -C bundle ... .`.
    for count, path in enumerate(root.rglob("*"), 2):
        check_deadline()
        if count > MAX_BUNDLE_MEMBERS:
            raise ValueError("tool bundle exceeds its member limit")
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("tool bundles cannot contain links or special files")
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix()
        relative_file(name)
        total += path.stat().st_size
        if total > MAX_RUNTIME_BYTES:
            raise ValueError("tool bundle exceeds its file/byte limit")
        if name in {"SHA256SUMS", "build.log"}:
            continue
        actual.add(name)
        if expected.get(name) != sha256(path):
            raise ValueError(f"tool bundle checksum mismatch: {name}")
    if actual != set(expected) or "manifest.json" not in actual:
        raise ValueError("tool checksum list is incomplete")
    if (root / "manifest.json").stat().st_size > 8 * 1024**2:
        raise ValueError("oversized tool bundle manifest")
    manifest = json.loads((root / "manifest.json").read_text())
    if manifest.get("schema") != 1 or manifest.get("architecture") != "aarch64":
        raise ValueError("unsupported tool bundle manifest")
    tests = manifest.get("selftests", [])
    if runtime_only:
        if (manifest.get('kind') != 'fo-workload-runtime' or tests
                or any(relative_file(name).parts[0] == 'selftests' for name in expected)):
            raise ValueError('workload runtime must not contain kernel selftests')
    else:
        selftest_paths(tests)
    for value in tests:
        path = root / relative_file(value["path"])
        if value.get("sha256") != expected.get(value["path"]) or not elf_info(path)["static"]:
            raise ValueError("invalid static selftest provenance")
        if not path.stat().st_mode & 0o111:
            raise ValueError("selftest executable mode was lost")
    tools = manifest.get("tools", [])
    if len(tools) != len(TOOLS) or {value.get("name") for value in tools} != set(TOOLS):
        raise ValueError("runtime bundle is missing a required workload tool")
    for value in tools:
        name = value["name"]
        if (value.get("path") != "bin/" + name or value.get("binary") != "libexec/" + name
                or value.get("sha256") != expected.get("libexec/" + name) or not value.get("version")):
            raise ValueError("invalid runtime tool provenance")
        if not (root / "bin" / name).stat().st_mode & 0o111:
            raise ValueError("runtime wrapper executable mode was lost")
        elf_info(root / "libexec" / name)
    if "lib/ld-linux-aarch64.so.1" not in expected:
        raise ValueError("runtime loader is missing")
    for value in manifest.get("packages", []):
        name = value.get("path", "")
        if not name.startswith("packages/") or value.get("sha256") != expected.get(name):
            raise ValueError("invalid staged package provenance")
    return manifest, expected


def verify_prepared(root: Path):
    """Check the small transfer artifact against the original full-bundle sums."""
    expected = read_checksums(root)
    actual, total = set(), 0
    for count, path in enumerate(root.rglob("*"), 2):
        check_deadline()
        if count > 64 or path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("prepared artifact contains links, special files, or too many members")
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix()
        if name not in PREPARED_METADATA | {"SHA256SUMS"} and not re.fullmatch(
                r"selftests/[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
            raise ValueError("unexpected prepared artifact file")
        total += path.stat().st_size
        if total > MAX_PREPARED_BYTES:
            raise ValueError("prepared artifact exceeds its byte limit")
        actual.add(name)
        if name != "SHA256SUMS" and expected.get(name) != sha256(path):
            raise ValueError(f"prepared artifact checksum mismatch: {name}")
    manifest = json.loads((root / "manifest.json").read_text())
    members = prepared_files(manifest)
    if actual != members | {"SHA256SUMS"}:
        raise ValueError("prepared artifact is incomplete")
    if any(name not in members and relative_file(name).parts[0] not in RUNTIME_PREFIXES
           for name in expected):
        raise ValueError("full tool bundle contains an unsupported file")
    if not members <= expected.keys():
        raise ValueError("prepared artifact checksum list is incomplete")
    if (not isinstance(manifest, dict) or manifest.get("schema") != 1
            or manifest.get("architecture") != "aarch64" or manifest.get("build_mode") != "unprivileged-job"):
        raise ValueError("prepared artifact requires an in-job tool bundle")
    revision(manifest.get("kernel_revision", ""))
    for key in ("runtime_source_manifest_sha256", "runtime_source_checksums_sha256", "builder_toolchain_sha256"):
        if not isinstance(manifest.get(key), str) or not re.fullmatch(r"[a-f0-9]{64}", manifest[key]):
            raise ValueError("prepared artifact is missing immutable runtime/toolchain provenance")
    if (sha256(root / "runtime-provenance.json") != manifest["runtime_source_manifest_sha256"]
            or sha256(root / "toolchain-provenance.json") != manifest["builder_toolchain_sha256"]):
        raise ValueError("prepared artifact provenance does not match its manifest")
    tests = manifest.get("selftests", [])
    for value in tests:
        path = root / relative_file(value["path"])
        if (value.get("sha256") != expected[value["path"]] or not elf_info(path)["static"]
                or not path.stat().st_mode & 0o111):
            raise ValueError("invalid prepared selftest or executable mode")
    return manifest, expected


def copy_members(source, destination, names):
    for name in sorted(names):
        check_deadline()
        relative = relative_file(name)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, target)


def publish_prepared_output(staged, output):
    check_deadline()
    output.rmdir()  # Only replace a caller-created empty directory.
    staged.replace(output)


def pack_prepared(source: Path, output: Path):
    """Transfer new selftests/provenance only; retain the complete checksum list."""
    source = source.resolve()
    manifest, _ = verify_bundle(source)
    with tempfile.TemporaryDirectory(prefix="fone-nightly-pack-", dir=output.parent) as directory:
        staged = Path(directory) / "prepared"
        staged.mkdir()
        copy_members(source, staged, prepared_files(manifest) | {"SHA256SUMS"})
        verify_prepared(staged)
        publish_prepared_output(staged, output)


def assemble_prepared(source: Path, runtime: Path, output: Path):
    """Restore an exact full bundle using the already-installed, verified runtime."""
    source, runtime = source.resolve(), runtime.resolve()
    manifest, expected = verify_prepared(source)
    if (sha256(runtime / "manifest.json") != manifest["runtime_source_manifest_sha256"]
            or sha256(runtime / "SHA256SUMS") != manifest["runtime_source_checksums_sha256"]):
        raise ValueError("local runtime does not match prepared artifact provenance")
    original, runtime_sums = verify_bundle(runtime, runtime_only=True)
    runtime_names = {name for name in runtime_sums if relative_file(name).parts[0] in RUNTIME_PREFIXES}
    if (set(expected) != prepared_files(manifest) | runtime_names
            or any(expected[name] != runtime_sums[name] for name in runtime_names)
            or manifest.get("tools") != original.get("tools")
            or manifest.get("packages") != original.get("packages")):
        raise ValueError("prepared artifact runtime contents differ from the installed bundle")
    with tempfile.TemporaryDirectory(prefix="fone-nightly-assemble-", dir=output.parent) as directory:
        staged = Path(directory) / "tools"
        staged.mkdir()
        copy_members(source, staged, prepared_files(manifest) | {"SHA256SUMS"})
        copy_members(runtime, staged, runtime_names)
        verify_bundle(staged)
        publish_prepared_output(staged, output)


def toolchain_state():
    compiler = run(["aarch64-linux-gnu-gcc", "--version"], capture=True).stdout.splitlines()[0]
    installed = run(["dpkg-query", "-W", "-f=${Package}\t${Version}\t${Architecture}\n"],
                    capture=True).stdout
    return compiler, installed


def finish_bundle(output, details, selftests, tools, packages, compiler, installed):
    (output / "builder-packages.tsv").write_text(installed)
    (output / "manifest.json").write_text(json.dumps({
        "schema": 1, **details, "architecture": "aarch64", "compiler": compiler,
        "selftests": selftests, "tools": tools, "packages": packages,
        "runtime": "bin wrappers use the bundled glibc loader; no target package installation required",
        "validation": "ELF architecture/static-link and shared-library closure only; DUT execution required",
    }, indent=2, allow_nan=False) + "\n")
    for path in sorted(output.rglob("*")):
        check_deadline()
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("output bundle cannot contain links or special files")
        if path.is_file() and path.name not in ("SHA256SUMS", "build.log"):
            os.utime(path, (details["source_date_epoch"], details["source_date_epoch"]))
    sums = [f"{sha256(path)}  {path.relative_to(output).as_posix()}\n"
            for path in sorted(output.rglob("*"))
            if path.is_file() and path.name not in ("SHA256SUMS", "build.log")]
    (output / "SHA256SUMS").write_text("".join(sums))


def build_in_job(args, output):
    """Cross-compile in a preinstalled image as the unprivileged slot user."""
    global DEADLINE
    if sys.platform != "linux" or os.geteuid() == 0:
        raise ValueError("--in-job requires an unprivileged Linux job container")
    if any(character.isspace() for character in str(output)):
        raise ValueError("kernel makefiles require a workspace path without whitespace")
    specification = read_selftest_spec(args.selftest_spec)
    DEADLINE = time.monotonic() + args.timeout
    previous_handler = signal.getsignal(signal.SIGTERM)
    def terminated(_signum, _frame):
        raise InterruptedError("tool preparation received SIGTERM")
    signal.signal(signal.SIGTERM, terminated)
    try:
        runtime = (args.runtime_bundle or WORKLOAD_RUNTIME).resolve()
        original, checksums = verify_bundle(runtime, runtime_only=True)
        metadata_path = args.toolchain_metadata
        if metadata_path.is_symlink() or metadata_path.stat().st_size > 1024**2:
            raise ValueError("invalid builder toolchain metadata")
        metadata = json.loads(metadata_path.read_text())
        selected_snapshot = args.debian_snapshot or metadata.get("debian_snapshot")
        if not isinstance(selected_snapshot, str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", selected_snapshot):
            raise ValueError("builder metadata must pin a Debian snapshot")
        if (metadata.get("schema") != 1 or metadata.get("debian_snapshot") != selected_snapshot
                or metadata.get("role") != "builder" or metadata.get("target_architecture") != "aarch64"
                or metadata.get('workload_manifest_sha256') != sha256(runtime / 'manifest.json')
                or metadata.get('workload_checksums_sha256') != sha256(runtime / 'SHA256SUMS')
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", metadata.get("base_image_id", ""))):
            raise ValueError("builder metadata does not match the pinned AArch64 toolchain")
        if original.get("debian_snapshot") != selected_snapshot:
            raise ValueError("runtime bundle does not match the selected Debian snapshot")
        os.environ.update(LC_ALL="C", TZ="UTC")
        compiler, installed = toolchain_state()
        if (compiler != metadata.get("compiler")
                or hashlib.sha256(installed.encode()).hexdigest() != metadata.get("builder_packages_sha256")):
            raise ValueError("installed builder packages differ from the recorded image")
        if shutil.disk_usage(output.parent).free < 12 * 1024**3:
            raise ValueError("tool preparation requires a 12 GiB workspace reserve")
        with tempfile.TemporaryDirectory(prefix="fone-nightly-build-", dir=output.parent) as directory:
            staging = Path(directory)
            prepared = staging / "prepared"
            prepared.mkdir()
            archive, epoch = source_archive(args, staging)
            os.environ["SOURCE_DATE_EPOCH"] = str(epoch)
            selftests = build_selftests(prepared, archive, staging / "build", args.jobs,
                                       specification=specification)
            for name in sorted(checksums):
                check_deadline()
                relative = relative_file(name)
                if relative.parts[0] in RUNTIME_PREFIXES:
                    destination = prepared / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(runtime / relative, destination)
            shutil.copyfile(runtime / "manifest.json", prepared / "runtime-provenance.json")
            shutil.copyfile(metadata_path, prepared / "toolchain-provenance.json")
            details = {"build_mode": "unprivileged-job", "kernel_repository": REPOSITORY,
                "kernel_revision": args.kernel_revision, "source_archive_sha256": sha256(archive),
                "source_date_epoch": epoch, "builder_role": metadata["role"],
                "builder_base_image_id": metadata["base_image_id"],
                "builder_toolchain_sha256": sha256(metadata_path),
                "builder_script_sha256": sha256(Path(__file__)),
                "selftest_spec_sha256": sha256(args.selftest_spec),
                "debian_snapshot": metadata["debian_snapshot"],
                "runtime_source_manifest_sha256": sha256(runtime / "manifest.json"),
                "runtime_source_checksums_sha256": sha256(runtime / "SHA256SUMS"),
                "runtime_debian_snapshot": original["debian_snapshot"],
                "limits": {"timeout_seconds": args.timeout, "make_jobs": args.jobs,
                           "source_fetch_bytes": MAX_SOURCE_FETCH, "source_archive_bytes": MAX_SOURCE_ARCHIVE,
                           "source_members": MAX_SOURCE_MEMBERS}}
            finish_bundle(prepared, details, selftests, original['tools'], original['packages'], compiler, installed)
            verify_bundle(prepared)
            check_deadline()
            # Publication is atomic; a failed build leaves only an empty output.
            output.rmdir()
            prepared.replace(output)
    finally:
        DEADLINE = None
        signal.signal(signal.SIGTERM, previous_handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--in-job", action="store_true", help="use the shared nonroot builder; no Docker or package installation")
    mode.add_argument("--pack-prepared", type=Path, metavar="FULL_BUNDLE",
                      help="pack only new selftests and provenance for transfer")
    mode.add_argument("--assemble-prepared", type=Path, metavar="PREPARED_DIR",
                      help="assemble the full bundle using the exactly matching local runtime")
    parser.add_argument("--selftest-spec", type=Path, help="explicit JSON list of selftest build recipes")
    parser.add_argument("--kernel-revision", type=revision)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--kernel-source", type=Path, help="Git repository; only committed objects are read")
    source.add_argument("--kernel-archive", type=Path, help="plain git archive tar with embedded commit ID")
    parser.add_argument("--output", type=Path, help="new or empty output directory")
    parser.add_argument("--runtime-bundle", type=Path,
                        help="verified image workloads; default /opt/fo-lab/workloads inside the builder")
    parser.add_argument("--toolchain-metadata", type=Path, default=BUILDER_METADATA)
    parser.add_argument("--jobs", type=int, default=2, help="parallel headers jobs for --in-job (1–4)")
    parser.add_argument("--builder-image", default=DEFAULT_IMAGE,
                        help="shared fo-lab builder image, already provisioned by the lab operator")
    parser.add_argument("--debian-snapshot", type=snapshot,
                        help="require this snapshot; defaults to the operator-pinned builder metadata")
    parser.add_argument("--timeout", type=int, default=1800,
                        help="complete in-job preparation budget, or host Docker phase budget, in seconds")
    args = parser.parse_args(argv)
    if args.timeout < 60 or args.timeout > 7200:
        parser.error("--timeout must be between 60 and 7200 seconds")
    if not 1 <= args.jobs <= 4:
        parser.error("--jobs must be between 1 and 4")
    if args.assemble_prepared and args.runtime_bundle is None:
        parser.error("--assemble-prepared requires --runtime-bundle")
    if args.output is None or (args.kernel_revision is None and not (args.pack_prepared or args.assemble_prepared)):
        parser.error("--kernel-revision and --output are required when building tools")
    if not (args.pack_prepared or args.assemble_prepared) and args.selftest_spec is None:
        parser.error("building tools requires --selftest-spec")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error("output directory must be empty; refusing to mix different builds")
    if "," in str(output):
        parser.error("output path cannot contain a comma (Docker bind-mount syntax)")
    if args.pack_prepared or args.assemble_prepared:
        global DEADLINE
        DEADLINE = time.monotonic() + args.timeout
        previous_handler = signal.getsignal(signal.SIGTERM)
        def terminated(_signum, _frame):
            raise InterruptedError("tool artifact preparation received SIGTERM")
        signal.signal(signal.SIGTERM, terminated)
        try:
            if args.pack_prepared:
                pack_prepared(args.pack_prepared, output)
            else:
                assemble_prepared(args.assemble_prepared, args.runtime_bundle, output)
        finally:
            DEADLINE = None
            signal.signal(signal.SIGTERM, previous_handler)
        print(f"Tool artifact ready: {output}")
        return
    if args.in_job:
        build_in_job(args, output)
        print(f"Tool bundle ready: {output}")
        return
    if os.getuid() == 0:
        parser.error("run the host builder as an unprivileged user")
    with tempfile.TemporaryDirectory(prefix="fone-tools-", dir=output.parent) as directory:
        staging = Path(directory)
        archive, _epoch = source_archive(args, staging)
        inspected = json.loads(run(["docker", "image", "inspect", args.builder_image], capture=True).stdout)[0]
        if inspected.get("Architecture") != "amd64":
            raise ValueError("builder image must be linux/amd64")
        read_selftest_spec(args.selftest_spec)
        shutil.copyfile(args.selftest_spec, staging / "selftests.json")
        shutil.copyfile(__file__, staging / "build_tools.py")
        result = staging / "result"
        result.mkdir()
        name = "fone-tools-builder-" + uuid.uuid4().hex[:12]
        command = ["docker", "run", "--rm", "--name", name, "--platform=linux/amd64",
                   "--cpus=4", "--memory=6g", "--pids-limit=512", "--cap-drop=ALL",
                   "--user", f"{os.getuid()}:{os.getgid()}",
                   "--mount", f"type=bind,source={staging},target=/input,readonly",
                   "--mount", f"type=bind,source={result},target=/workspace"]
        if args.runtime_bundle:
            command += ["--mount", f"type=bind,source={args.runtime_bundle.resolve()},target=/runtime,readonly"]
        command += [inspected["Id"], "python3", "-u", "/input/build_tools.py", "--in-job",
                    "--kernel-revision", args.kernel_revision, "--kernel-archive", "/input/" + archive.name,
                    "--output", "/workspace/tools", "--selftest-spec", "/input/selftests.json",
                    "--timeout", str(args.timeout), "--jobs", str(args.jobs)]
        if args.debian_snapshot is not None:
            command += ["--debian-snapshot", args.debian_snapshot]
        if args.runtime_bundle:
            command += ["--runtime-bundle", "/runtime"]
        try:
            with (output / "build.log").open("w") as log:
                print(f"Building tools; detailed output: {output / 'build.log'}", flush=True)
                run(command, timeout=args.timeout, stdout=log, stderr=subprocess.STDOUT)
        finally:
            subprocess.run(["docker", "rm", "--force", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        verify_bundle(result / "tools")
        shutil.copyfile(output / "build.log", result / "tools/build.log")
        (output / "build.log").unlink()
        publish_prepared_output(result / "tools", output)
    print(f"Tool bundle ready: {output}\nVerify with: (cd {output} && sha256sum -c SHA256SUMS)")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"tool build failed: {error}", file=sys.stderr)
        sys.exit(1)
