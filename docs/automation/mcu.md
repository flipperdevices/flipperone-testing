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

The caller sends source run/attempt, PR commit, the published UF2/table URLs and
the name of the run's firmware artifact (request schema 3). The receiver validates
the internal PR head, Build workflow and source, derives the only acceptable URLs
from the PR branch and commit, and reads both images from that artifact when the
request names one: the archive is size-bounded, its signed download is followed
without the API token, and the `manifest.json` inside it must name the same two
published files and state the build identity the firmware compiled in (`schema`
2, `build.commit` and `build.dirty`). That declared commit must be a prefix of
the PR head and the tree must be clean. A manifest that states no identity,
which is what firmware from before this contract produces, is accepted and the
commit is read back out of the converted image instead; a published image, which
has no manifest, is always read that way. Without an artifact the URLs are the
source and the `publish` job must have succeeded. Either way each image is read once and its size
and SHA-256 pinned in provenance. The partition table must match the converter's
qualified hash. Schema 2 requests, which also carry caller-side hashes and sizes,
remain accepted.
The fo-lab converter validates layout and embedded commit before preparation.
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
