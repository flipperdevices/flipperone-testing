# MCU Firmware and Runtime Checks

Qualification installs Linux and MCU from one successful dev update bundle.
Its manifest pins both revisions. The MCU component build must have succeeded,
and the f2 UF2 checksum must match both manifests.
A bundle may reuse an MCU revision from an earlier Linux bundle.

## Image conversion

fo-lab owns the
[A/B converter](https://github.com/flipperdevices/flipperone-github-runner/blob/dev/fo_lab/programmers/mcu_ab.py).
The runner invokes its standalone offline archive.
`mcu-image --describe` supplies the supported partition-table SHA-256 and layout.
Candidate selection records the policy and archive hash;
conversion requires the same archive.

The runner downloads the official dev partition table pinned by that hash.
Its publishing commit may differ from the firmware commit.
Unknown tables and malformed UF2 files fail before upload or flashing.
Saved selections require converter provenance.

The converter places firmware in slot A, invalidates slot B,
and preserves the Data/NVM boundary at `0x10f02000`.
Before publishing `mcu-swd.uf2`, the runner verifies the conversion receipt
against input hashes, output bytes/hash, and selected policy.
Conversion requires no hardware.

The runtime commit string is read from the verified UF2
and checked against the full source revision.

## Installation and restoration

The job leases probe and DUT USB connectors and uses `fo upload` / `fo prepare`.
fo-lab verifies fallback images, SWD readback, and runtime identities.
Its cleanup restores the original MCU, NVM snapshot, and Linux after lease release.
Tests retain the original MCU baseline as the hardware-UID reference.

## Runtime checks

The [profile descriptor](../../tests/profiles/qualification.py) defines selected
checks, checkpoints, and dependencies.
[MCU runtime tests](../../tests/product/system/test_mcu_runtime.py)
define property assertions, comparison tolerances, and command completion criteria.
Use [collection and run results](runs.md#inspect-selected-tests)
for the current selection and actual outcomes.

MCU qualification flashes and verifies the selected MCU image, then enters
`mcu-standalone` with Linux and the CPU app stopped.
The desktop must report `no app is running`.
The [standalone power-bus check](../../tests/product/power/test_mcu_standalone.py)
scans the MCU `main` I2C bus for the GPIO expander, USB-PD controller,
USB-C mux, fuel gauge, and charger. It runs only with Linux stopped,
when the MCU alone drives the shared bus.

A required transition returns to `linux` and refreshes SSH connection data,
including after a standalone check fails. The MCU job uses the lab's existing
Linux image for checks with the CPU app running. Linux qualification checks
MCU continuity across reboots of the selected Linux image.

Runtime identity must match the selected firmware and original hardware UID.
Continuity comparisons use observations from the checkpoints selected by the profile.
Missing output, timeout, incomplete embedded tests, or `FAILED` fail
the corresponding check.
`charger.enabled` must be `0` or `1`.

Runtime diagnostics check thread stack headroom (`top 0`), battery and
charger readings (`power info`), and registration of the CPU control apps
(`desktop list_apps`). The runtime tests and
[board expectations](../../tests/product/board_expectations.py) define the limits.

The [haptic check](../../tests/product/controls/test_mcu_haptic.py) runs only in
qualification because the lab baseline firmware predates `hmi_test`.
`RET: 0` means the service accepted the request into its queue.
The check does not verify completion of the asynchronous I2C operation
or physical vibration.

The firmware's aggregate `unit_tests` command reports executed case names
and a final status. Retain both in the run evidence.
NVM tests write and remove `ut_*` keys;
fo-lab restores the baseline NVM snapshot after the job.

The runtime checks collect `dmesg` once per MCU checkpoint as diagnostic evidence.
Log messages and collection failures are attached without a separate log-health
result.

Allure retains firmware provenance, bounded command responses, parsed results,
and sanitized logs and probe transcripts.
See [evidence rules](../reference/result-contract.md#evidence).
Software observations and physical input/output require their respective
test methods and fixtures; a runtime command result applies to its recorded scope.
