# CPU, RAM, and Storage

The goal is computation within the specified tolerance
and stored data that can be read without corruption and persists as required.
Check resource availability, operation under load, and error handling.
Assess performance against separate numerical criteria.

## Initial checks

| Area | Check |
| --- | --- |
| CPU | Core configuration, reference computation, and output comparison |
| RAM | Available size and a complete pass over allocated memory |
| Storage | Write and read reference data, then compare content |
| System | Control remains available; no unexpected restart or hang |

Record the algorithm, size, duration, parallelism, and completion status.
Testing part of RAM does not verify all memory;
file operations do not verify every storage region.

Linux qualification writes and verifies a 128 MiB file on UFS with fio CRC32C.
It retains that file and records its SHA-256, filesystem UUID, mounted root,
and inode before the planned reboot. After the selected Linux image returns
with a new boot ID, qualification verifies the file identity and recalculates
its checksum.

Every nightly and RC run includes removable-storage verification. The default
discovers one SD card with one supported filesystem (FAT, exFAT, ext4, XFS or
Btrfs), connected to the DUT. A USB-SD-mux must stay on the DUT side during the
lease. With several filesystems or an explicit USB test volume, set
`FONE_NIGHTLY_REMOVABLE_MOUNT` to the existing mount on the DUT.

The mux's `dut` mode does not establish physical card detection. Switching the
mux does not toggle the slot's mechanical card-detect signal. If Linux sees no
card, check the adapter seating and ribbon connection before changing filesystem
setup. See the [manufacturer's operation guide](https://linux-automation.com/usbsdmux-M01/product-operation.html).

The agent checks the backing device, uses an existing SD mount or creates a
private temporary mount, writes and verifies a separate 1 MiB file with fio
CRC32C, then removes the file and its own mount. It never formats media,
repartitions it, or falls back to UFS when SD is absent. If the DUT sees no SD
card, the case is explicitly skipped with the reason in Allure, native checks
and the phase summary. This resource absence is accepted by the completion
gate. A present card without a supported filesystem, ambiguous storage,
an invalid explicit mount, mount failures and CRC errors still fail qualification.

## Extended coverage

Check combined loads, RAM size variants, memory exhaustion,
full storage, operation errors, and recovery.
Where persistence across restart is required, complete writes
as specified, restart, and read again.

For interrupted operations, define permitted data changes.
Also test profiles and updates in [Linux](linux/README.md)
and [update testing](linux/boot-recovery.md).

## Evidence

Retain the tool and version, parameters, reference output or checksum,
actual processed size, completion status, and errors.
Resource metrics and temperature supplement correctness checks.

Numerical performance and resource use criteria: TBD.
Temperature and consumption are covered in [power](power.md),
GPU and decoding in [media](audio-video.md),
and AI acceleration in [NPU](npu.md).
