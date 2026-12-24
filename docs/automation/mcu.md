# MCU Firmware and Runtime Checks

Qualification installs Linux and MCU from one successful Nightly or Release Candidate bundle.
Its manifest pins both revisions. The MCU component build must have succeeded,
and the f2 UF2 checksum must match both manifests.
The MCU artifact key must match the pinned revision and publication ref.
An RC pin can use `0.2.0-rc3` or `refs/tags/0.2.0-rc3`. The selection retains
the original pin and uses the short tag in the artifact key.
Tagged RCs can list `dev` as the source branch, but the component manifest
must match the pinned tag. Only dev publications can use legacy keys without
`__ref`. A bundle may reuse an MCU revision from an earlier Linux bundle.

## MCU image

The job downloads the original f2 UF2 and its matching ELF. It checks the
size and SHA-256 and uploads `flipperone-mcu-firmware.uf2` unchanged.
PR smoke also uses only the firmware UF2 from the publication or build artifact.
fo-lab checks the installed A/B layout and selects the inactive slot over SWD.
Provision a new DUT with the factory A/B layout before adding it to the lab.

The runtime commit string is read from the verified UF2
and checked against the full source revision.

## Installation and restoration

The job leases probe and DUT USB connectors and uses `fo upload` / `fo prepare`.
fo-lab verifies fallback images, SWD readback, and runtime identities.
Its cleanup restores the original MCU, NVM snapshot, and Linux after lease release.
Tests retain the original MCU baseline as the hardware-UID reference.

## Explicit MCU recovery tests

Nightly runs [these four cases](../../tests/e2e/mcu_recovery/test_mcu_recovery.py)
in a separate pytest session after MCU System and Units on the same lease.
The step is mandatory for Nightly only. RC, PR smoke and direct MCU workflow
runs keep their existing selections. Results under `test-results/recovery`
join System and Units in the MCU Allure report.

The [input helper](../../tools/prepare_mcu_recovery.py) verifies the Units
installation receipt against the current lease. Both previous sessions must
finish without interruption or quarantine. It uses the selected MCU publication's f2 recovery
UF2 and normal BIN, the updater at that source revision and a checksum-pinned
python-periphery wheel. It records the installed MCU version and Linux root
UUID before switching to standalone mode. The test checks the Linux identity
again after booting through the configured recovery entry.

These tests write MCU flash. Use a qualified f2 place with
`mcu_bootsel`, `mcu_recovery`, a pinned Linux boot entry and
the operator's fault injection setting enabled for the erase cases. Reserve
`mcu-cli`, `mcu-log`, `cpu-console`, `probe-cli` and both Probe and DUT USB.
The [fo-lab recovery contract](https://github.com/flipperdevices/flipperone-github-runner/blob/dev/docs/mcu-recovery.md)
describes the host configuration and rollback procedure.

For a separate manual run inside a leased job, use

```sh
python3 -m pytest tests/e2e/mcu_recovery \
  --mcu-state mcu-standalone --mcu-recovery-manifest recovery-inputs.json \
  --system-timeout-seconds 7200 --system-output test-results/mcu-recovery \
  --alluredir test-results/mcu-recovery/allure-results
```

The local JSON manifest must contain these fields.

| Field | Required value |
| --- | --- |
| `schema`, `hardware`, `target` | `1`, `"flipper-one"`, `"f2"` |
| `source_revision` | Full MCU commit SHA |
| `expect` | `rp2350_firmware_target` set to `"2"`, `rp2350_firmware_commit_dirty` set to `"false"`, `rp2350_firmware_commit` and `rp2350_firmware_version` from device info |
| `linux` | Pinned `BUILD_ID`, `kernel`, `profile` and `root_uuid` strings |
| `recovery`, `normal` | Recovery UF2 with table and normal BIN from the same f2 build |
| `updater`, `periphery` | Official `scripts/updater.py` and its Python periphery wheel |

Each of the four files needs a local `path` and a lowercase `sha256` digest.
Relative paths start at the manifest directory. The recovery UF2 includes the
partition table and full firmware for A with TBYB clear. Current images also
erase B's first 4 KiB sector. Use a fo-lab version that accepts and verifies
these erase pages.

The first three cases install recovery on a healthy device, after erasing
both 4 KiB A/B headers, and after also erasing the 8 KiB table area. They
verify the fault in BOOTSEL where applicable, check MCU services, reboot A
and compare the recovery bytes, table and Data before cleanup.

The fourth case boots the pinned Linux profile from recovery A and stops the
I2C sender after 128 blocks. The retry must abort the interrupted attempt
and reach DONE. Linux poweroff must commit B automatically. The test reboots
B and checks its bytes, cleared TBYB, erased A header, table and Data.
The interruption affects the sender process only. Each sender operation needs
250 seconds left in the suite and a Linux profile with systemd supporting
`ExitType=cgroup` and cgroup v2. If SSH loses the result, the test uses the
leased CPU console to block a delayed start and stop the entire sender unit.
Without confirmation it quarantines the DUT, leaves the inputs in place and
defers flash restoration to fo-lab lease cleanup.

Each case asks fo-lab to snapshot flash before writes and normally restore it on exit.
The test checks the restored flash digest, identity and slot. An unconfirmed
restore quarantines the DUT for the rest of the run and preserves any earlier
test failure. Lease cleanup remains responsible for unfinished sessions.

## Runtime checks

The [profile descriptor](../../tests/profiles/qualification.py) defines selected
checks, checkpoints, and dependencies.
[MCU runtime tests](../../tests/mcu/test_runtime.py)
define property assertions, comparison tolerances, and command completion criteria.
Use [collection and run results](runs.md#inspect-selected-tests)
for the current selection and actual outcomes.

MCU qualification flashes and verifies the selected MCU image, then enters
`mcu-standalone` with Linux and the CPU app stopped.
The desktop must report `no app is running`.
The [standalone power-bus check](../../tests/mcu/test_power.py)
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
The test-owned fixtures in [mcu_fixtures.py](../../tests/fixtures/mcu.py) keep
standalone, Linux-online and smoke baselines separate. Qualification records them
at the explicit preparation steps. Smoke captures once after runtime preparation,
before the first MCU check. A missing or failed capture fails continuity without
taking a new baseline during that check; other reachable diagnostics still run.
The MCU log is optional evidence, read once per checkpoint. Identity expectations
and the prepared hardware UID are supplied as fixtures to the product tests.
Missing output, timeout, incomplete embedded tests, or `FAILED` fail
the corresponding check.
`charger.enabled` must be `0` or `1`, and a reading the device did not take is reported as `n/a` rather than as a number.

Runtime diagnostics check thread stack headroom (`top 0`) and registration of the CPU control apps (`desktop list_apps`).
Battery and charger readings (`power info`) are checked at the standalone checkpoint only, because Linux drives the same power ICs.
The runtime tests and [board expectations](../../tests/linux/board_expectations.py) define the limits.

The [haptic check](../../tests/mcu/test_haptic.py) runs only in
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
`qualification-mcu-system` (including installation and standalone
embedded units), then `qualification-mcu-units` (the Linux-online embedded unit
command). Together their selections cover the complete
`qualification-mcu` profile. Each step also checks its own console observation
window, with distinct `system-final` and `units-final` checkpoints. Test bodies are shared with nightly.
The second step validates the preparation's lease ID, rechecks both live
identities, and uses that prepared pair without another flash. It still runs
after a system testcase failure when preparation is valid. Both step outcomes
must pass; missing, skipped, failed or cancelled tests cannot pass the final gate.
Separate result directories feed one Allure report. An installation or MCU
readback-verification failure stops qualification immediately after recording
that failure and collecting diagnostics. During MCU crash recovery the guard
moves `lease-summary.json` to `lease-summary.recovering.json`. Both the workflow
gate and the units process require the original file. The guard restores it only
after verifying recovery, including SSH when Linux is running. The original
testcase stays failed even when recovery succeeds and units can proceed.

The common workflow retains `mcu_stage: all | system | units` for future
separate-runner scheduling. Current PR calls always use `all`. A standalone units
stage prepares its own pair and lease; another lease's preparation is rejected.
MCU Build no longer schedules a separate hardware unit job for PRs. Non-PR unit
runs keep their existing behavior.

The receiver validates the source run, attempt, workflow and internal PR head.
It derives the f2 UF2 URL from the PR branch and commit. If the caller names
a build artifact, the receiver follows its signed URL without the API token,
bounds the archive size and checks the firmware filename in `manifest.json`.
For schema 2 manifests the declared commit must be a prefix of the PR head
and the tree must be clean. Older manifests use the embedded commit.
Without an artifact the publication must have succeeded.

The receiver pins the size and SHA-256 of the original UF2. Schema 2 requests
also supply these values for verification. Legacy table fields are ignored.
Both live firmware identities must match before product testing. The returned
receipt binds system/unit outcomes and the report URL to that exact source run,
attempt, full commit and system run (plus the UF2 hash for schema 2). Missing, skipped, cancelled or
failed tests cannot pass the source check. Caller timeout/cancellation requests
cancellation of its particular remote run; fo-lab owns cleanup/restoration.

By default a PR run writes only the MCU and tests it against the Linux the
stand already has (its fo-lab baseline). Installation reads that Linux identity
before the MCU write; the installation report, every later identity check and
the unit step require the same build, kernel and profile, and no Linux write.
fo-lab then restores only the MCU after the lease. MCU repository variable
`FONE_MCU_LINUX_BUILD` instead fixes an exact update-bundle build from
`FONE_MCU_LINUX_CHANNEL` (default `nightly`; `release-candidate` requires an
explicit build): that bundle is downloaded, written and verified as in nightly,
and its number, manifests, identities and hashes are pinned in provenance.
Nightly, not the PR run, covers the latest Linux. The receiver ref is `FONE_SYSTEM_TESTS_REF` (normally `main`) and its workflow
is `FONE_SYSTEM_TESTS_WORKFLOW` (normally `pr-mcu-smoke.yml`).

PR reports use `pr-mcu-smoke` without history or TestOps. Allure HTML is published
using system-testing's existing S3 secrets and archived with sanitized evidence.
The result and report links return to the MCU check. Nightly retains its existing
reporting. Fork PRs are excluded from the secret/hardware path.

For manual qualification of a newer MCU against a known Linux bundle, the
Nightly MCU input `mcu_revision` accepts a full published dev revision. It verifies
the successful component build, manifest, firmware hash and both live identities.
Linux remains independently pinned by its
bundle. This explicit selection does not alter ordinary nightly bundle pairing
or the PR artifact path. Use one MCU source per run (`mcu_request` or `mcu_revision`).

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
