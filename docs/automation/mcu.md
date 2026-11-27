# MCU Firmware and Runtime Checks

Qualification installs Linux and MCU from one successful dev update bundle.
Its manifest pins both revisions. The MCU component build must have succeeded,
and the f2 UF2 checksum must match both manifests.
A bundle may reuse an MCU revision from an earlier Linux bundle.

## Explicit MCU recovery coverage

The dedicated recovery tests run separately from runtime continuity and require
an operator-qualified fo-lab place with `mcu_bootsel` and `mcu_recovery` enabled.
Lease all four Probe UARTs plus Probe and DUT USB. fo-lab owns snapshots, SWD,
BootROM programming, nonpersistent BLS selection and baseline restoration.

```sh
python -m pytest tests/product/firmware/test_mcu_recovery.py \
  --mcu-state mcu-standalone --mcu-recovery-manifest recovery-inputs.json \
  --system-timeout-seconds 7200 --system-output test-results/mcu-recovery \
  --alluredir test-results/mcu-recovery/allure-results
```

The manifest pins `schema: 1`, `hardware: "flipper-one"`, `target: "f2"`, the full
`source_revision`, `expect` MCU device-info fields and `linux` identity
(`BUILD_ID`, `kernel`, `profile`, `root_uuid`). Each of `recovery`, `normal`,
`updater`, `periphery` has a local `path` and SHA-256. Relative paths resolve
against the manifest. Recovery UF2 and normal BIN must be from that f2 build;
the updater is the pinned official script and periphery is its pinned wheel.
No embedded image URLs, credentials or baseline digests are test constants.

Recovery UF2 contains its own partition table and full MCU firmware without
TBYB. It restores a usable MCU in A without an existing valid partition table.
Linux and a subsequent I2C update are required only by the fourth test:

- `test_healthy_recovery`
- `test_recovery_with_invalid_ab`
- `test_recovery_without_partition_table`
- `test_interrupted_i2c_update`

Each product body declares its Allure steps and checks each operation's returned
observation immediately. The first three install the single recovery UF2, check
MCU identity, applications and power service, perform an ordinary A reboot, and
read back recovery bytes, TBYB, partition table and Data before cleanup.

Fault injection is a separate fo-lab operation. The missing-table case erases the
whole 8 KiB table area and both 4 KiB A/B boot headers. Independent readback
confirms each erase, then a fresh BOOTSEL entry confirms picotool recognizes no
partitions. Data is preserved. This does not erase the entire flash chip.

The fourth case boots pinned Linux automatically, interrupts the official I2C
sender after 128 blocks, and checks BUSY/RUNNING, no error, active A and no armed
reset. A separate retry must abort the old attempt and reach DONE while A still
runs. Clean Linux poweroff must commit B automatically. The test then verifies
an ordinary B reboot, MCU services, the committed B bytes, cleared TBYB, erased
A header, partition table and Data. This is a sender process interruption,
not a physical cable break or power cut.

Every case backs up the original full flash before writes. The context's final
step restores the bench baseline and independently verifies its flash, identity
and slot, including after a failed product assertion. An unconfirmed return
quarantines the controller. A cleanup error is retained separately when the
test body already failed, preserving the primary failure.

Recovery is an explicit selection; it is not added to CI or the existing
qualification profile. Its BOOTSEL entry uses the fo-lab operation directly.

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
including after a standalone check fails. The MCU job installs the explicitly
selected Linux image and verifies its live build, kernel and profile after
returning from standalone mode. Linux qualification checks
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

The shared MCU profile also checks two live Linux/MCU operations:

- Read interconnect protocol register `0x0080` over I2C and require version 1.
- Set the link RGB LED off and red through `flipper-one-leds`, then read its
  volatile MCU register `0x0310` and require `0x0000` and `0xf800`. Restore the
  original intensity, brightness and trigger in `finally`; cleanup failure fails
  the case. This checks register control, not emitted light.

LED readback waits up to one second for the Linux LED workqueue to apply each
requested value; a sysfs write alone is not proof that the MCU received it.
The helper uses `/dev/i2c-N` and one combined `I2C_RDWR` transaction per read.
It identifies the bound MCU from device tree, never unbinds the kernel driver,
and reads only the version and LED registers, not read-to-clear interrupts or
power/reset controls. The pinned Linux needs i2c-dev and the MCU/LED drivers.
Both live firmware identities are rechecked before each interconnect operation.

## External MCU PR builds

The MCU Build workflow dispatches `pr-mcu-smoke.yml` here and waits for its exact
result receipt. That entry calls `nightly-mcu.yml` with the complete MCU profile.
The hardware job, Allure report and diagnostics appear in system-testing Actions;
the source MCU PR check links the run and propagates its outcome.

Configure the same fine-grained PAT as `MCU_PR_TEST_TOKEN` in both repositories:
owner `flipperdevices`, selected repositories MCU firmware and system-testing,
`Actions: write` (includes read). One PAT has the same permissions on both
selected repositories. It dispatches/polls/cancels in system-testing and reads
the source MCU artifact. No token is passed in request JSON or sent to signed
artifact storage URLs.

One hardware job holds one runner allocation and lease across two separate steps:
`qualification-mcu-system` (25 checks, including installation and standalone
embedded units), then `qualification-mcu-units` (the Linux-online embedded unit
command). Their disjoint selections cover the same 26 cases as the complete
`qualification-mcu` profile. Test bodies are shared with nightly.
The second step validates the preparation's lease ID, rechecks both live
identities, and uses that prepared pair without another flash. It still runs
after a system testcase failure when preparation is valid. Both step outcomes
must pass; missing, skipped, failed or cancelled tests cannot pass the final gate.
Separate result directories feed one Allure report. An installation or MCU
readback-verification failure stops qualification immediately after recording
that failure and collecting diagnostics. The unit step requires a successful
same-lease preparation receipt; it is not started after failed preparation.
A failed product testcase after successful preparation does not suppress units.

The common workflow retains `mcu_stage: all | system | units` for future
separate-runner scheduling. Current PR calls always use `all`. A standalone units
stage prepares its own pair and lease; another lease's preparation is rejected.
MCU Build no longer schedules a separate hardware unit job for PRs. Non-PR unit
runs keep their existing behavior.

The caller sends source run/attempt, PR commit, immutable `firmware-f2` artifact
ID and UF2/table hashes. The receiver validates the internal PR head, Build
workflow and artifact ownership, ZIP/file hashes and qualified partition table.
The fo-lab converter validates layout and embedded commit before preparation.
Both live firmware identities must match before product testing. The returned
receipt binds system/unit outcomes and the report URL to that exact source run,
attempt, full commit, UF2 hash and system run. Missing, skipped, cancelled or
failed tests cannot pass the source check. Caller timeout/cancellation requests
cancellation of its particular remote run; fo-lab owns cleanup/restoration.

By default the Linux resolver selects the latest successful nightly once, with
its coherence and 48-hour freshness policy. Its exact bundle number, manifests,
runtime identities and hashes are pinned in provenance for the remainder of the
run. A later publication cannot change the selected pair. MCU repository
variable `FONE_MCU_LINUX_BUILD` optionally fixes an exact update-bundle build;
`FONE_MCU_LINUX_CHANNEL` defaults to `nightly`. `release-candidate` requires an
explicit build. The receiver ref is `FONE_SYSTEM_TESTS_REF` (normally `main`) and its workflow
is `FONE_SYSTEM_TESTS_WORKFLOW` (normally `pr-mcu-smoke.yml`). Before either draft
PR is merged, use ref `ssecsd/issue-10-mcu-system-smoke` and workflow
`nightly-mcu.yml`: that registered workflow accepts `mcu_request` and uses the
same PR run name, full profile and receipt. Remove overrides after registration
of the dedicated PR entry on the default branch.

PR reports use `pr-mcu-smoke` without history or TestOps. Allure HTML is published
using system-testing's existing S3 secrets and archived with sanitized evidence.
The result and report links return to the MCU check. Nightly retains its existing
reporting. Fork PRs are excluded from the secret/hardware path.

For manual qualification of a newer MCU against a known Linux bundle, the
Nightly MCU input `mcu_revision` accepts a full published dev revision. It verifies
the successful component build and manifest, firmware/table hashes, qualified
converter and both live identities; Linux remains independently pinned by its
bundle. This explicit selection does not alter ordinary nightly bundle pairing
or the PR artifact path. Use one MCU source per run (`mcu_request` or `mcu_revision`).

The hosted `framework-validation` workflow checks the dispatch source validation,
artifact preparation, qualification behavior and product collection without a
DUT. Hosted checks do not establish hardware compatibility.
Nightly and PR jobs declare `FO_SUITE=integration` because both images are
installed, so fo-lab restores the full baseline after lease release.

The runtime checks collect `dmesg` once per MCU checkpoint as diagnostic evidence.
Log messages and collection failures are attached without a separate log-health
result.

Allure retains firmware provenance, bounded command responses, parsed results,
and sanitized logs and probe transcripts.
See [evidence rules](../reference/result-contract.md#evidence).
Software observations and physical input/output require their respective
test methods and fixtures; a runtime command result applies to its recorded scope.
