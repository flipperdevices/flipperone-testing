#!/usr/bin/env python3
"""The storage stages: ``storage`` (UFS), ``storage-removable`` and ``storage-after-reboot``.

``storage.py ufs|removable|after-reboot`` reads its request from stdin, refuses it whole
when it breaks a rule (nothing written), and otherwise runs the stage on the shared stage
services of ``_watchdog``. This process is the direct child of sudo: it owns the mount
check, the pinned descriptor, the scratch directory and the pending reference, and starts
fio in its own process group.
"""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
from types import SimpleNamespace

import _watchdog


MAX_REQUEST_BYTES = 4096
# Action word -> stage name, the stage's results/ prefix and label.
STAGES = {"ufs": "storage", "removable": "storage-removable", "after-reboot": "storage-after-reboot"}
EXPECTED_KEYS = ("expected_boot_id", "expected_uuid", "expected_fsroot", "expected_sha256", "expected_inode")
# The keys each action accepts.
REQUEST_KEYS = {"ufs": {"output", "storage_root", "retain_reference", "size_mib", "timeout", "reference_name",
                        "max_temp_mc"},
                "removable": {"output", "storage_root", "max_temp_mc"},
                "after-reboot": {"output", *EXPECTED_KEYS, "size_mib", "timeout", "reference_name", "max_temp_mc"}}
MAX_SIZE_MIB = 128
MAX_TIMEOUT_SECONDS = 60
# The retained reference is one dot-file directly in the output directory, never a path.
REFERENCE_NAME = re.compile(r"\.[a-z0-9-]+\.bin")


def command_json(argv, logfile):
    _watchdog.run_command(argv, 15, logfile)
    try:
        return json.loads(Path(logfile).read_text())
    except (ValueError, OSError) as exc:
        raise _watchdog.StageFailure(f"Invalid JSON from {argv[0]}") from exc


def is_ufs_driver(block_name):
    block = _watchdog.SYS / "class/block" / block_name / "device"
    if not block.exists():
        return False
    device = block.resolve()
    for ancestor in (device, *device.parents):
        driver = ancestor / "driver"
        if driver.is_symlink() and "ufshcd" in driver.resolve().name.lower():
            return True
    return False


@contextmanager
def removable_storage_root(selected, output):
    """Use the explicit mount or one unambiguous SD filesystem, without formatting."""
    if selected is not None:
        yield selected
        return
    with tempfile.TemporaryDirectory(prefix='fone-sd-discovery-') as temporary:
        data = command_json(['lsblk', '--json', '--paths', '--output', 'NAME,TYPE,FSTYPE,MOUNTPOINTS'],
                            Path(temporary) / 'discovery.log')
    filesystems = []
    cards = 0
    def visit(node):
        if node.get('fstype') in {'vfat', 'exfat', 'ext4', 'xfs', 'btrfs'}:
            filesystems.append(node)
        for child in node.get('children', []):
            visit(child)
    for disk in data.get('blockdevices', []):
        card = _watchdog.SYS / 'class/block' / Path(disk.get('name', '')).name / 'device/type'
        if disk.get('type') == 'disk' and card.is_file() and _watchdog.read_text(card) == 'SD':
            cards += 1
            visit(disk)
    if not cards:
        raise _watchdog.StageFailure('No SD card is visible to the DUT; removable storage verification is unavailable',
                                     'missing_removable')
    if len(filesystems) != 1:
        raise _watchdog.StageFailure('Expected one SD-card filesystem; found ' + str(len(filesystems))
                                     + '. Connect a prepared SD card or set FONE_NIGHTLY_REMOVABLE_MOUNT')
    selected = filesystems[0]
    mounts = [name for name in selected.get('mountpoints', []) if name]
    if len(mounts) == 1:
        if Path(mounts[0]) == Path('/'):
            raise _watchdog.StageFailure('The running root filesystem cannot be selected as removable test storage')
        yield Path(mounts[0])
        return
    if mounts:
        raise _watchdog.StageFailure('SD filesystem has ambiguous mounts; select FONE_NIGHTLY_REMOVABLE_MOUNT')
    # The caller uses a private mount namespace. This mount is never published to the DUT desktop.
    if os.readlink('/proc/self/ns/mnt') == os.readlink('/proc/1/ns/mnt'):
        raise _watchdog.StageFailure('Automatic SD mounting requires a private mount namespace')
    # Removed only by os.rmdir, which cannot descend into a card still mounted there.
    target = Path(tempfile.mkdtemp(prefix='fone-nightly-sd-'))
    try:
        _watchdog.run_command(['mount', '-o', 'rw,nosuid,nodev,noexec', '--', selected['name'], str(target)],
                              15, Path(output) / 'storage-removable-mount.log')
    except BaseException as exc:
        # A stop can arrive after the mount syscall completed: unmount before the directory goes.
        try:
            unmount(target, output)
        except _watchdog.StageFailure:
            pass  # "not mounted" is the expected answer here; the log keeps it
        try:
            os.rmdir(target)
        except OSError as error:
            raise _watchdog.StageFailure(f'{exc}; the mountpoint {target} was left in place: {error}',
                                         getattr(exc, 'status', 'error')) from error
        raise
    try:
        yield target
    finally:
        try:
            unmount(target, output)
        except _watchdog.StageFailure as exc:
            raise _watchdog.StageFailure(f'Cannot unmount the SD card; its mountpoint {target} and files were '
                                         f'left in place') from exc
        os.rmdir(target)


def unmount(target, output):
    """umount ``target`` even after a stop or a lost lease: only its own bound ends it."""
    _watchdog.run_command(['umount', '--', str(target)], 15, Path(output) / 'storage-removable-unmount.log',
                          interruptible=False)


def verify_ufs_storage(storage_root, output):
    return verify_storage(storage_root, output)


def storage_mount(path, output, stage):
    data = command_json(
        ["findmnt", "--json", "--target", str(path), "--output", "SOURCE,FSTYPE,TARGET,UUID,ID,FSROOT"],
        Path(output) / f"{stage}-findmnt.log")
    mounts = data.get("filesystems", [])
    if len(mounts) != 1:
        raise _watchdog.StageFailure("Cannot determine an unambiguous storage filesystem")
    return mounts[0]


def verify_storage(storage_root, output, *, removable=False):
    storage_root = Path(storage_root).resolve(strict=True)
    if not storage_root.is_dir():
        raise _watchdog.StageFailure("Storage test root must be an existing directory")
    prefix = "storage-removable" if removable else "storage"
    mount = storage_mount(storage_root, output, prefix)
    supported = {"ext4", "xfs", "btrfs"}
    if removable:
        if mount.get("target") != str(storage_root):
            raise _watchdog.StageFailure("Selected removable storage must be a mounted filesystem")
        supported.update(("vfat", "exfat"))
    if mount.get("fstype") not in supported:
        raise _watchdog.StageFailure(f"Unsupported storage filesystem: {mount.get('fstype')}")
    sources = [str(mount.get("source", "")).split("[", 1)[0]]
    if mount["fstype"] == "btrfs":
        uuid = str(mount.get("uuid", ""))
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", uuid):
            raise _watchdog.StageFailure("Cannot verify btrfs filesystem UUID")
        devices = _watchdog.SYS / "fs/btrfs" / uuid / "devices"
        if not devices.is_dir():
            raise _watchdog.StageFailure("Cannot verify all btrfs backing devices through sysfs")
        sources = ["/dev/" + entry.resolve().name for entry in devices.iterdir()]
        if not sources:
            raise _watchdog.StageFailure("btrfs backing device list is empty")
        for missing in (devices.parent / "devinfo").glob("*/missing"):
            if _watchdog.read_text(missing) != "0":
                raise _watchdog.StageFailure("Refusing fio on a degraded btrfs filesystem with missing devices")
    verified = []
    for index, source in enumerate(sources):
        if not source.startswith("/dev/") or not stat.S_ISBLK(os.stat(source).st_mode):
            raise _watchdog.StageFailure(f"Storage source is not a block device: {source}")
        columns = "NAME,TYPE,TRAN,RM" if removable else "NAME,TYPE,TRAN"
        data = command_json(["lsblk", "--json", "--inverse", "--paths", "--output", columns, source],
                            Path(output) / f"{prefix}-lsblk-{index}.log")
        disks = []
        pending = list(data.get("blockdevices", []))
        while pending:
            block = pending.pop()
            pending.extend(block.get("children", []))
            if block.get("type") == "disk":
                disks.append(block)
        if not disks:
            raise _watchdog.StageFailure(f"No physical backing disk found for {source}")
        for disk in disks:
            name = Path(disk.get("name", "")).name
            if removable:
                card_type = _watchdog.SYS / "class/block" / name / "device/type"
                is_sd = name.startswith("mmcblk") and card_type.is_file() and _watchdog.read_text(card_type) == "SD"
                if disk.get("rm") not in (True, "1") and disk.get("tran") != "usb" and not is_sd:
                    raise _watchdog.StageFailure(f"Storage is not verified removable: {disk.get('name')}")
            elif disk.get("tran") != "ufs" and not is_ufs_driver(name):
                raise _watchdog.StageFailure(f"Storage is not verified UFS: {disk.get('name')}")
            verified.append(disk["name"])
    key = "removable_disks" if removable else "ufs_disks"
    return {"root": str(storage_root), "mount": mount, key: sorted(set(verified))}


@contextmanager
def pin_removable_mount(verified):
    fd = os.open(verified["root"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        proc = _watchdog.PROC / str(os.getpid())
        info = _watchdog.read_text(proc / "fdinfo" / str(fd))
        mount_id = re.search(r"^mnt_id:\s*(\d+)$", info, re.M)
        if not mount_id or mount_id[1] != str(verified["mount"].get("id")):
            raise _watchdog.StageFailure("Selected removable mount changed before the write/read check")
        # Keep the verified mount open for scratch creation, fio and cleanup.
        yield proc / "fd" / str(fd)
    finally:
        os.close(fd)


def storage_checksum(path, output, stage, timeout, monitor=None):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise _watchdog.StageFailure("Storage reference must be a regular file")
    log = output / f"{stage}-sha256.log"
    _watchdog.run_command(["sha256sum", "--", str(path)], timeout, log, monitor)
    digest = _watchdog.read_text(log).partition(" ")[0]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise _watchdog.StageFailure("sha256sum did not report a SHA-256 checksum")
    return digest


def storage_file_identity(mount, inode):
    uuid, fsroot = mount.get("uuid"), mount.get("fsroot")
    if not uuid or not fsroot:
        raise _watchdog.StageFailure("Cannot identify the storage reference filesystem and its mounted root")
    return {"filesystem_uuid": uuid, "filesystem_root": fsroot, "inode": inode}


def storage_after_reboot(args):
    current_boot = _watchdog.boot_id()
    if current_boot != args.expected_boot_id:
        raise _watchdog.StageFailure(f"Expected boot {args.expected_boot_id}, found {current_boot}")
    reference = args.output / args.reference_name
    reference_stat = reference.lstat()
    if reference_stat.st_size != args.size_mib * 1024 * 1024:
        raise _watchdog.StageFailure("Storage reference size changed after reboot")
    mount = storage_mount(reference, args.output, args.stage)
    identity = storage_file_identity(mount, reference_stat.st_ino)
    expected = {"filesystem_uuid": args.expected_uuid, "filesystem_root": args.expected_fsroot,
                "inode": args.expected_inode}
    if identity != expected:
        raise _watchdog.StageFailure(f"Storage reference identity changed after reboot: expected {expected}, "
                                     f"found {identity}")
    actual = storage_checksum(reference, args.output, args.stage, args.timeout)
    evidence = {"path": str(reference), "boot_id": current_boot,
                "expected_sha256": args.expected_sha256, "sha256": actual, **identity}
    _watchdog.write_json(args.output / "storage-after-reboot-checksum.json", evidence)
    if actual != args.expected_sha256:
        raise _watchdog.StageFailure(f"Storage reference SHA-256 changed after reboot: "
                                     f"expected {args.expected_sha256}, found {actual}")
    return evidence


def validate_fio_result(path, expected_bytes):
    try:
        data = json.loads(Path(path).read_text())
    except (ValueError, OSError) as exc:
        raise _watchdog.StageFailure("fio did not produce valid JSON") from exc
    jobs = data.get("jobs", [])
    if len(jobs) != 1:
        raise _watchdog.StageFailure("fio must report exactly one completed verification job")
    job = jobs[0]
    if job.get("error") != 0:
        raise _watchdog.StageFailure(f"fio verification reported error {job.get('error')}")
    written = job.get("write", {}).get("io_bytes", 0)
    verified = job.get("read", {}).get("io_bytes", 0)
    if written < expected_bytes or verified < expected_bytes:
        raise _watchdog.StageFailure(f"fio verification incomplete: wrote {written}, read {verified}, "
                                     f"expected {expected_bytes}")
    return {"written_bytes": written, "verified_bytes": verified, "job": job}


def workload(args, monitor, *, reference_path=None):
    """The fio write/read check of the ``storage`` or ``storage-removable`` stage."""
    output = args.output
    log = output / (args.stage + ".log")
    removable = args.stage == "storage-removable"
    reference = None
    with ExitStack() as resources:
        if removable:
            selected = resources.enter_context(removable_storage_root(args.storage_root, output))
            verified = verify_storage(selected, output, removable=True)
        else:
            verified = verify_ufs_storage(args.storage_root or output, output)
        root = resources.enter_context(pin_removable_mount(verified)) if removable else verified["root"]
        size = args.size_mib * 1024 * 1024
        free = shutil.disk_usage(root).free
        reserve_mib = 1 if removable else 512
        if free < size + reserve_mib * 1024 * 1024:
            raise _watchdog.StageFailure(f"Insufficient free space for bounded fio file and {reserve_mib} MiB reserve")
        deadline = time.monotonic() + args.timeout
        scratch = resources.enter_context(tempfile.TemporaryDirectory(prefix="fone-nightly-fio-", dir=root))
        path = Path(scratch) / "data.bin"
        result_path = output / f"{args.stage}-fio.json"
        command = ["fio", "--name=nightly-verify", "--filename=" + path.name,
                   "--size=" + str(size), "--rw=write", "--bs=1M", "--ioengine=psync",
                   "--direct=" + ("0" if removable else "1"), "--iodepth=1", "--numjobs=1", "--verify=crc32c",
                   "--do_verify=1", "--verify_fatal=1", "--verify_dump=0", "--end_fsync=1",
                   "--output-format=json", "--output=" + str(result_path)]
        command_result = _watchdog.run_command(command, args.timeout, log, monitor, cwd=scratch)
        checked = validate_fio_result(result_path, size)
        if getattr(args, "retain_reference", False):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _watchdog.StageFailure("Storage stage exceeded its verification budget", "timeout")
            identity = storage_file_identity(verified["mount"], path.lstat().st_ino)
            digest = storage_checksum(path, output, args.stage, remaining, monitor)
            retained = reference_path if reference_path is not None else output / args.reference_name
            # Publish the verified inode atomically, including on a retry.
            path.replace(retained)
            reference = {"path": str(retained), "boot_id": _watchdog.boot_id(), "sha256": digest,
                         "size_mib": args.size_mib, **identity}
    result = {"storage": verified, "command": command_result, "verification": checked}
    if reference:
        result["reference"] = reference
    return result


def positive(value):
    """A whole number above zero; a JSON true is no number here."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def text(value):
    return isinstance(value, str) and value != "" and "\x00" not in value


def parse_request(action, request):
    """The stage's options from the host's request, refused whole when it breaks any rule.

    The request reaches a process running under sudo, so every key and value is checked
    here; the namespace carries the attribute names the stage code reads.
    """
    unknown = set(request) - REQUEST_KEYS[action]
    if unknown:
        raise _watchdog.Refused(f"{STAGES[action]} request has unknown keys: {sorted(unknown)}")
    defaults = {"storage_root": None, "retain_reference": False, "reference_name": None, "max_temp_mc": None,
                # The removable stage writes 1 MiB within 60 s; neither is the host's to choose.
                "size_mib": 1 if action == "removable" else MAX_SIZE_MIB, "timeout": MAX_TIMEOUT_SECONDS}
    args = SimpleNamespace(**{**defaults, **request})
    args.stage = STAGES[action]
    output = _watchdog.output_path(request)
    # Only the workspace's ancestors are resolved (the reference path is reported resolved):
    # prepare_output must see a symbolic link in place of results/ or its workspace.
    args.output = output.parent.parent.resolve() / output.parent.name / output.name
    if not (positive(args.size_mib) and args.size_mib <= MAX_SIZE_MIB):
        raise _watchdog.Refused(f"Storage test size_mib must be a positive integer of at most {MAX_SIZE_MIB}")
    if not (positive(args.timeout) and args.timeout <= MAX_TIMEOUT_SECONDS):
        raise _watchdog.Refused(f"Storage stage timeout must be a positive integer of at most "
                                f"{MAX_TIMEOUT_SECONDS} seconds")
    if not isinstance(args.retain_reference, bool):
        raise _watchdog.Refused("Request retain_reference must be true or false")
    if args.storage_root is not None:
        if not (text(args.storage_root) and args.storage_root.startswith("/")):
            raise _watchdog.Refused("Request storage_root must be an absolute path without NUL")
        args.storage_root = Path(args.storage_root)
    if args.retain_reference and args.storage_root is not None:
        raise _watchdog.Refused("Retained storage reference requires the workload output filesystem")
    name = args.reference_name
    if name is not None and not (isinstance(name, str) and REFERENCE_NAME.fullmatch(name)):
        raise _watchdog.Refused("Request reference_name must be one name of the form .<a-z0-9->.bin")
    if name is None and (args.retain_reference or action == "after-reboot"):
        raise _watchdog.Refused("Request reference_name is required with a storage reference")
    if action == "after-reboot":
        missing = [key for key in EXPECTED_KEYS if key not in request]
        if missing:
            raise _watchdog.Refused(f"storage-after-reboot request lacks {missing}")
        if not all(text(getattr(args, key)) for key in ("expected_boot_id", "expected_uuid", "expected_fsroot")):
            raise _watchdog.Refused("Request expected_boot_id, expected_uuid and expected_fsroot must be "
                                    "non-empty strings without NUL")
        if not (isinstance(args.expected_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", args.expected_sha256)):
            raise _watchdog.Refused("Expected SHA-256 must contain 64 lowercase hexadecimal digits")
        if not positive(args.expected_inode):
            raise _watchdog.Refused("Request expected_inode must be a positive integer")
    if args.max_temp_mc is not None and not positive(args.max_temp_mc):
        raise _watchdog.Refused("Request max_temp_mc must be a positive integer or null")
    return args


def run(argv, lease):
    """Stage ``argv`` (``ufs``, ``removable`` or ``after-reboot``) under the armed lease; its exit code."""
    if len(argv) != 1 or argv[0] not in STAGES:
        _watchdog.print_reply({"status": "refused", "error": "usage: storage.py ufs|removable|after-reboot",
                               "lease": lease})
        return 2
    action = argv[0]
    try:
        args = parse_request(action, _watchdog.read_request(MAX_REQUEST_BYTES))
    except _watchdog.StageFailure as exc:
        # Refused, or interrupted while the request was read: nothing written.
        _watchdog.print_reply({"stage": STAGES[action], "status": exc.status, "error": str(exc), "lease": lease})
        return 2 if isinstance(exc, _watchdog.Refused) else 1
    if action == "after-reboot":
        # No baseline gate and no monitor: the stage runs after the planned reboot.
        return _watchdog.run_stage(args.stage, args.output, lambda _monitor, _directory: storage_after_reboot(args),
                                   lease=lease, monitored=False, rotate=True, writes=True)
    pending = None

    @contextmanager
    def prepare():
        # The verified file waits in a private directory until the final monitor sample passed.
        nonlocal pending
        with tempfile.TemporaryDirectory(prefix=".storage-reference-", dir=args.output) as directory:
            pending = Path(directory) / "data.bin"
            yield

    def publish(result):
        retained = args.output / args.reference_name
        pending.replace(retained)
        result["reference"]["path"] = str(retained)

    def reported(result):
        # Only a stage that passed reports a reference; a failed attempt keeps the last one's file.
        return result if result["status"] == "pass" else {key: value for key, value in result.items()
                                                          if key != "reference"}

    retain = args.retain_reference
    return _watchdog.run_stage(
        args.stage, args.output, lambda monitor, _directory: workload(args, monitor, reference_path=pending),
        lease=lease, monitored=True, rotate=True, writes=True, max_temp_mc=args.max_temp_mc,
        prepare=prepare if retain else None, publish=publish if retain else None,
        write=lambda result: _watchdog.write_json(args.output / (args.stage + ".json"), reported(result)),
        reply=reported)


def main(argv=None):
    """Run ``ufs``, ``removable`` or ``after-reboot`` with the stop handlers installed and the stdout lease armed."""
    return _watchdog.serve(sys.argv[1:] if argv is None else list(argv), run)


if __name__ == "__main__":
    # The host reads exit 255 as a lost SSH connection: only 0, 1 and 2 leave the stage.
    code = main()
    sys.exit(code if code in (0, 1, 2) else 1)
