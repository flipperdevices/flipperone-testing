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

`pr-mcu-smoke.yml` receives a `workflow_dispatch` request and calls
`nightly-mcu.yml`. Its one hardware job holds one runner/lease across two test
steps: `qualification-mcu-system` (25 checks, including installation and
standalone embedded units), then `qualification-mcu-units` (the Linux-online
embedded unit command). Their disjoint selections cover exactly the same 26
cases as the complete `qualification-mcu` profile. Test bodies are shared.

The units step consumes the first step's verified preparation, checks its lease
ID against the current lease, rechecks both live identities, and does not flash
or allocate another runner. A failed system case does not suppress units when
the prepared pair is still valid. Both step outcomes must pass the final gate;
missing, skipped, failed or cancelled steps cannot produce a successful PR check.
Separate result directories are merged into one Allure report.

The reusable `workflow_call` exposes `mcu_stage: all | system | units`; `all` is
the default and the PR receiver always uses it. Later callers can schedule the
stages on separate runners. A standalone units stage installs/verifies the same
selected pair on its own lease; preparation from another lease is rejected.
The MCU Build workflow has no separate hardware unit job on PRs. Direct units
remain available for non-PR builds.

The MCU Build workflow waits for its f2 artifact, passes the immutable GitHub
artifact ID plus UF2/partition-table hashes, and waits for the system run.
The receiver validates the build workflow, source SHA/attempt, current internal
PR head, artifact ownership, ZIP digest when supplied by GitHub, selected file
hashes, and qualified partition-table policy before conversion or flashing.
The exact UF2 goes through the same fo-lab converter as nightly; its embedded
commit must match the full PR head. By default, select the latest successful
nightly Linux bundle once, before preparation, and pin its build number,
manifests, runtime identities and hashes in this run's provenance. Downloads and
tests use that exact selection; a later nightly publication cannot change it.
An explicit bundle build number remains available as an override.

Configuration before enabling the MCU caller:

| Repository | Setting | Purpose |
| --- | --- | --- |
| MCU | Secret `FONE_SYSTEM_TESTS_TOKEN` | Token with Actions write on system-testing: dispatch, read runs/artifacts, cancel |
| MCU | Variable `FONE_MCU_LINUX_BUILD` | Optional exact update-bundle build number; empty selects the latest successful nightly |
| MCU | Variable `FONE_MCU_LINUX_CHANNEL` | Defaults to `nightly` with a 48-hour freshness limit; `release-candidate` requires an explicit build number |
| MCU | Variable `FONE_SYSTEM_TESTS_REF` | Defaults to `main`; branch/ref containing the receiver and shared changes |
| MCU | Variable `FONE_SYSTEM_TESTS_WORKFLOW` | Defaults to `pr-mcu-smoke.yml`; use `nightly-mcu.yml` to validate a draft receiver before merging |
| system-testing | Secret `FONE_MCU_ARTIFACTS_TOKEN` | Actions read and Pull requests read on MCU for source validation/artifact download |
| system-testing | Existing `QA_AWS_ACCESS_KEY_ID`, `QA_AWS_SECRET_ACCESS_KEY` | HTML report publication |

Use fine-grained PATs scoped to those repositories. An App-based setup must mint
and refresh installation tokens for the wait (installation tokens expire after
one hour); do not store a one-time installation token as a permanent secret.
The ordinary repository `GITHUB_TOKEN` does not
grant the caller access to the other private repository. The dispatched workflow
must first exist on the system-testing default branch; see GitHub's
[workflow dispatch API](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event).
The selected bundle must satisfy the resolver's coherence and freshness policy;
the run records and verifies both live identities before exercising the pair.

To validate this pair of draft PRs without merging, set the MCU repository's
`FONE_SYSTEM_TESTS_WORKFLOW` to `nightly-mcu.yml` and `FONE_SYSTEM_TESTS_REF` to
`ssecsd/issue-10-mcu-system-smoke`. That workflow already exists on the default
branch; the selected draft ref supplies the new external-request input and run
name. After the receiver is available on the default branch, remove those two
overrides. Both paths invoke the same hardware job with `mcu_stage=all` by default.
The `framework-validation` PR workflow checks Python behavior and product
collection on a hosted runner, independently of hardware credentials.

The request JSON has `schema: 1`, `request_id: mcu-<run_id>-<run_attempt>`,
positive integer `run_id`, `run_attempt`, `artifact_id`, `pr_number`,
`linux_build_number` (positive integer, or null for automatic nightly selection),
`linux_channel`, full `firmware_commit` and `source_sha`,
and `uf2_name`, `uf2_sha256`, `table_name`, `table_sha256`.
The source script builds it from the current PR event and downloaded f2 files.

The caller matches the unique request ID, then follows that run ID through its
queue and completion. Its PR check links the system run, artifacts and Allure
HTML. A result receipt must match source run/attempt, full commit, UF2 hash and
system run ID; both workflow and test outcomes must be successful. Failure,
cancelled/skipped tests, missing results, and timeout fail the MCU check and the
existing aggregate `build` check. Cancelling the caller requests cancellation of
its system run. The caller waits at most three hours, including queue time;
the system job has a separate 110-minute budget including downloads and reports.
An accepted dispatch whose run cannot be discovered has no cancellable run ID;
the remote job timeout still applies.

PR reports use `pr-mcu-smoke` with no history restore or TestOps upload. Nightly
keeps its existing reporting. Fork PRs remain excluded from secret/hardware jobs.
Nightly and external runs declare `FO_SUITE=integration` because they install both components,
so fo-lab restores the full baseline on teardown.

The runtime checks collect `dmesg` once per MCU checkpoint as diagnostic evidence.
Log messages and collection failures are attached without a separate log-health
result.

Allure retains firmware provenance, bounded command responses, parsed results,
and sanitized logs and probe transcripts.
See [evidence rules](../reference/result-contract.md#evidence).
Software observations and physical input/output require their respective
test methods and fixtures; a runtime command result applies to its recorded scope.
