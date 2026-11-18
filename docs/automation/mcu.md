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

The helper uses `/dev/i2c-N` and one combined `I2C_RDWR` transaction per read.
It identifies the bound MCU from device tree, never unbinds the kernel driver,
and reads only the version and LED registers, not read-to-clear interrupts or
power/reset controls. The pinned Linux needs i2c-dev and the MCU/LED drivers.
Both live firmware identities are rechecked before each interconnect operation.

## External MCU PR builds

The MCU Build workflow calls `pr-mcu-smoke.yml` through native `workflow_call`,
pinned to a reviewed system-testing commit. It calls the same `nightly-mcu.yml`
as Nightly MCU. No dispatch, polling, cross-repository PAT or result receipt is
needed: the hardware job and its artifacts belong to the caller's Build run,
and GitHub propagates its outcome directly to the MCU PR check.

GitHub requires compatible repository visibility: a public caller can only
call public reusable workflows/actions; a private caller can use private or
public ones. Organization sharing alone does **not** permit public → private.
MCU is currently public and system-testing private, so that mismatch blocks the
native call before runner allocation. The repository owners must resolve it
before end-to-end qualification can execute; these PRs do not change visibility.
See [GitHub access rules](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations#access-to-reusable-workflows).

For private callers of private system-testing, enable Settings → Actions →
General → Access → Accessible from repositories in `flipperdevices`. GitHub
supplies its own short-lived scoped installation token for the private action.
For public system-testing, ordinary public action download needs no PAT.
The shared `.github/actions/system-testing-source` action materializes the test
package from its pinned archive into `system-testing/`, avoiding cross-repository
checkout with the caller's repository-scoped token.
Both workflow and source-action references are pinned to full commit SHAs;
when updating test implementation, update the source-action pin first, then the
MCU caller's workflow pin. Relative nested workflow references resolve from the
same system-testing commit as the PR entry workflow.

One hardware job holds one runner allocation and lease across two separate steps:
`qualification-mcu-system` (25 checks, including installation and standalone
embedded units), then `qualification-mcu-units` (the Linux-online embedded unit
command). Their disjoint selections cover the same 26 cases as the complete
`qualification-mcu` profile. Test bodies are shared with nightly.
The second step validates the preparation's lease ID, rechecks both live
identities, and uses that prepared pair without another flash. It still runs
after a system testcase failure when preparation is valid. Both step outcomes
must pass; missing, skipped, failed or cancelled tests cannot pass the final gate.
Separate result directories feed one Allure report.

The common workflow retains `mcu_stage: all | system | units` for future
separate-runner scheduling. Current PR calls always use `all`. A standalone units
stage prepares its own pair and lease; another lease's preparation is rejected.
MCU Build no longer schedules a separate hardware unit job for PRs. Non-PR unit
runs keep their existing behavior.

`actions/download-artifact` downloads only `firmware-f2` from the current caller
run (no repository, run-id or token override). The preparer validates the internal
PR event and full head commit, exact firmware and partition-table filenames,
file bounds and qualified partition-table hash. It records source run/attempt,
PR commit and input hashes. The same fo-lab converter used by nightly validates
UF2 layout and its embedded commit before flashing. Both firmware identities
must match before product testing.

By default the Linux resolver selects the latest successful nightly once, with
its coherence and 48-hour freshness policy. Its exact bundle number, manifests,
runtime identities and hashes are pinned in provenance for the remainder of the
run. A later publication cannot change the selected pair. MCU repository
variable `FONE_MCU_LINUX_BUILD` optionally fixes an exact update-bundle build;
`FONE_MCU_LINUX_CHANNEL` defaults to `nightly`. `release-candidate` requires an
explicit build. No dispatch-ref/workflow variables or cross-repository secrets
are used.

PR reports use `pr-mcu-smoke`, without history or TestOps. Allure HTML and sanitized
evidence are stored as a GitHub artifact in the MCU Build run and linked in its
job summary; report-generation or upload errors fail the job. Native reusable
workflows receive secrets from the caller, not from system-testing, so PR runs
do not require the system repository's S3 credentials. Nightly keeps its S3,
history and TestOps publication. The existing aggregate MCU `build` check also
requires system qualification to pass. Caller concurrency/cancellation applies
to this native job; fo-lab owns lease cleanup and baseline restoration.
Fork PRs are excluded from the hardware path.

The hosted `framework-validation` workflow checks the source materializer,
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
