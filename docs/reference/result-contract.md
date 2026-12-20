# Result and Evidence Rules

Native pytest records supply test outcomes and timing. The reporting wrapper
preserves the execution status; rendering or upload success cannot change a
failed test invocation into a pass.
See [Allure reports and publication](../automation/reports.md) for commands
and publication destinations.

## Execution status

Assertions produce failed tests. Setup and execution errors produce broken
tests. Skips require a reason.

A case that fails only because of a reported product defect is marked in
[known issues](../../tests/known_issues.py) and linked to its report.
It still runs. While the defect is present it is reported as an expected
failure (skipped in Allure, with the report in its links), and it counts as a
completed check. When the product is fixed, a marked case fails as an
unexpected pass until the mark is removed. A check that observes anything
beyond the reported defect fails as usual.

The wrapper requires a fresh native results directory and records UTC execution
boundaries, exit status and result UUIDs in `fone-run.json`. The finalizer validates
native sessions against this metadata before rendering. Missing sessions/results
and abnormal termination are infrastructure findings. An interrupted current
item is broken. Preparation failure before the first test produces a broken
infrastructure outcome. Hard process or runner loss can prevent teardown and
final report collection.

Use steps for distinct operations inside a test. Keep independent device checks
and kernel binaries as separate cases. Measurements, controller phases,
attachments and the overall verdict do not create additional passing cases.

## Selection and execution records

Use records from the same source revision and run.

| Source | Information |
| --- | --- |
| [Profile descriptor](../../tests/profiles/qualification.py) and test markers | Selected checks, parametrization, checkpoints, and required runtime |
| [Pytest collection](../automation/runs.md#inspect-selected-tests) | Resolved items for the requested selection, before execution |
| `fone-run.json` and native Allure results | Execution boundaries, item results, parameters, and evidence |
| `native-checks.json` for qualification | Resolved node IDs by phase (`plan`), recorded checks, required runtime, and blocking reasons |
| `summary.json` and `nightly.xml` for qualification | Phase completion; the JSON also records declared workload parameters and budgets |

Compare selection with actual execution when assessing a run.
A collected item has no execution result until it runs.

## Qualification completion

The completion gate evaluates this execution profile. The release owner makes
release decisions under the [release cycle](../release/cycle.md), including
accepted limitations during hardware stabilization. A release exception preserves
the failed or incomplete profile result.

The [profile descriptor](../../tests/profiles/qualification.py) selects domain
and preparation checks. [Completion policy](../../src/fone_testing/pytest_plugin/qualification_state.py)
compares the collected plan with actual testcase outcomes.
The adapter records execution in `native-checks.json`; the controller
retains phase outcomes in `summary.json` and `nightly.xml`.
All mandatory items must complete: pass, or end as an expected failure of a
reported defect. Filtering, missing items, mandatory skips, preparation failures,
and interruption fail the completion gate. Candidate installation or write/readback
verification failure stops further hardware cases. If preparation fails or
the controller quarantines the DUT, pytest reports the remaining selected
cases as skipped before fixture setup. Allure and `native-checks.json`
include the reason. The run stays failed and diagnostics still run.
Each qualification ends with the product console-diagnostics case. It asserts
against a fresh lease-bound snapshot after fixture finalizers and controller
collection, using the explicit `after_teardown` fixture. A late fault updates the
same native case, phase and qualification result. Existing cleanup failures are
preserved if a final assertion also fails. Evidence collection itself does not
choose this product verdict. Both split MCU jobs select the diagnostic case for
their observation window.

The adapter captures the mandatory plan before pytest and TestOps filters,
including every parameter variant and checkpoint. Completion checks node IDs
and their phases, so another execution cannot replace a missing check merely
by keeping the same total. Counts in the artifact are derived from this plan.
An incomplete run lists unfinished and unexpected node IDs in its
`native-coverage` summary. Each MCU step checks its own plan on the same lease;
its final console checkpoint identifies that step's observation window.
The Linux and MCU workflows use separate leases.
The final completion gate sets the run's exit status after testcase teardown.
A missing check or failed evidence gate is reported at run level, without
assigning that failure to the last executed product case.

Every functional or user-update case re-reads live Linux build/kernel/profile
and MCU identity before its action. A mismatched image fails that case's setup
even when SSH is available. No earlier install verdict substitutes for the
current identity observation. Profile scenarios restore the original candidate
before the next case; user-update targets are pinned to that candidate's rootfs.

SD verification is always selected. An explicit `FONE_NIGHTLY_REMOVABLE_MOUNT`
selects an existing removable mount; otherwise the agent discovers one
unambiguous SD filesystem, reuses its mount or temporarily mounts it in a private
namespace. No SD card visible to the DUT is an accepted resource skip, recorded
as `skipped` with `unavailable_resource` and `skip_reason` in native checks and
`skipped_checks` in its phase summary. This is the only accepted ordinary skip;
it does not count as a passed storage check. Present but unusable/ambiguous media,
an invalid explicit mount, CRC, transport and cleanup failures still fail the gate.
The agent never formats or repartitions storage.

Each profile selection declares its `runtime`: `linux`, `mcu`,
`mcu-standalone`, or `None` for checks that perform their own transition or need
no device runtime. The adapter records it in each check in `native-checks.json`
(schema 2). A checkpoint names an observation stage; runtime selects readiness.
Each operation validates the inputs and resources it actually needs. An earlier
product assertion or cleanup failure never substitutes for the current resource
state and cannot suppress unrelated checks. If restoration fails after a profile
scenario changed the DUT, the controller is quarantined: later cases cannot use
an unconfirmed device state. Finalization still restores the host-side deadline
and known-hosts selection.

Recorded workload arguments and budgets are checked against the declared
configuration before metrics are published. A conflicting CPU, RAM, storage or
network parameter fails reporting with the field and both values. Missing
evidence stays missing; it does not invent an executed configuration. When no
declaration is available, recorded parameters determine the metric history scope.

SSH exit 255 discards the cached Linux address. The next Linux case attempts
bounded state-only readiness and reloads the lease. Standalone MCU cases likewise
require verified CPU-off readiness. A failed acquisition fails that case's setup;
later cases retry instead of inheriting its outcome. No readiness retry flashes
firmware or resets workload baselines.

Each workload requires its own successful on-device baseline, matching boot ID,
and readable thermal sensors. A previous monitoring failure does not itself veto
another stage; unavailable monitoring fails that stage before load starts.
The workload agent enforces an upper temperature only when an explicit
`--max-temp-mc` limit is supplied; the qualification profile does not currently
supply one. Temperature measurements alone are not a thermal safety verdict.
Cancellation and the overall deadline prohibit further
operations; deadline exhaustion is a setup failure, not a skip. Evidence collection has its own grace
period. Planned reboot records the current boot ID immediately before restart
so an earlier unexpected reboot cannot satisfy the check.

Wi-Fi setup has its own workflow outcome; each Wi-Fi scenario acquires its
controller resources. The tool-build outcome is checked by the mandatory bundle
preflight, and tool installation validates the actual staged bundle. Missing
resources fail their own cases rather than producing cascade skips. Selection, firmware
download/verification and the test environment must succeed before qualification
starts.

Linux workflow reruns use the creation time of the requested `GITHUB_RUN_ATTEMPT`
from the workflow-attempt API. Each attempt has a fresh budget; queueing and
preparation within that attempt consume its overall window.
[Workflow timing policy](../../src/fone_testing/execution/workflow_start.py)
calculates the budget. `run-origin.json` retains the attempt, origin, and cutoff.
The default window is 210 minutes, the admission minimum is 200 minutes, and
the dispatch cutoff is 250 minutes. The job's 280-minute timeout leaves report
finalization headroom. CPU admission reserves 11,340 seconds, including 170 minutes
for the functional tail. These bounds do not promise simultaneous completion of
every per-operation maximum timeout.

The nightly update target comes from the candidate rootfs `BUILD_ID`. Its older
source is the newest older build the product updater publishes for the same
channel unless a workflow input or repository variable names one. The reserved
USB/AP topology comes from workflow inputs or the corresponding repository
variable for scheduled execution. Missing resource
inputs produce case-local failures or setup errors and cannot be converted into
skips or a successful qualification. Rootfs transaction results do not establish
that the updated root boots; the running candidate and the temporary older/newer
roots remain separate identities in evidence.

Selected `fone_support` preparation items remain mandatory but are excluded from
product TestOps coverage. The exporter selects `test_scope=product` results and
their referenced evidence. Full HTML retains every scope. See
[pytest metadata](pytest-metadata.md#preparation-framework-tests-and-run-context).

## Identity and history

Allure Report 3 uses `testCaseId` (falling back to `fullName`) and non-excluded
parameters for history: report suite, checkpoint and workload profile.
Parameterized cases also retain their pytest case ID so equal display
representations do not merge distinct variants.

Profiles execute the original domain methods, preserving their `fullName` and
`testCaseId`. Repeated checkpoints share a case identity and have separate
history identities. The internal `_fone_profile_case` selection index is removed from
native result parameters before history calculation and export; reordering
profile selections does not change a case's history.

- Wrapper `--suite` sets `FONE_REPORT_SUITE`, the report/history scope.
- Functional `FO_SUITE` selects the Linux/MCU lease contract.
- `fone_checkpoint(name)` or a `checkpoint` parameter distinguishes observations at
  different stages.
- `--fone-workload-profile` identifies workload settings. The test-owned
  qualification configuration derives it from `tests/linux/workloads/workload_parameters.py`;
  measurement export uses the same identity function in `runtime/workload.py`.
  Ethernet parallel stream count is included and checked against iperf's
  `num_streams`. Earlier reports without that setting keep their recorded
  identity; no stream count is inferred for missing evidence.
- Run/build IDs, source versions and secrets are excluded from history comparison.

The optional function marker `fone_identity(key, testops_id=...)` preserves a
case's `testCaseId` and binds it to an existing TestOps case independently of its
source path. Migrated tests keep the exact case key from their previous results.
`fullName` shows the current source. Migrated cases also keep the exact former
published name in `fone_identity(..., legacy_full_name=...)`. The adapter computes
`historyId` from that name and non-excluded parameters using the previous algorithm,
so TestOps reruns keep their execution identity. New marked cases use their stable
case key; unmarked cases use their current full name. Publication preserves the
computed `historyId`. Allure Report 3 uses its own history key described above.
See [stable case identity](pytest-metadata.md#stable-case-identity).

Keep identities stable when the checked contract is unchanged. Retain run, attempt,
lease, source revisions, bundle URL/hash/size, rootfs/kernel/MCU identity, tool
manifest and workload settings as provenance.

Candidate selection verifies build provenance and bundle hashes. The candidate
lists every installed profile in `linux.profiles`. The current baseline boots
Desktop-Computer and also installs Basic, Router and TV-Media-Box. The bundle and
rootfs manifests must agree on the full Basic pack and all required increments.
A bundle without a required pack
is not selected, and an installation report that does not name the same
profiles fails the installation case. The controller
verifies tool hashes and kernel revision. Native timestamps describe execution;
render time is recorded separately so archive rendering preserves the source
run's history date.

History restore selects earlier completed runs in the same repository, workflow,
branch and suite, including failed runs. It validates sealed provenance,
SHA-256, finite chronological timestamps, unique launches and finite metrics.
Limits are 1000 launches, 16 MiB of history and 32 MiB per downloaded archive.
Missing history means no prior comparison; transport/selection failures are
recorded separately. Local rendering accepts `--history`.

## Measurements

The [workload agent](../../tests/linux/workloads/workload_agent.py) saves stage
JSON/logs, fio/iperf JSON and sampled temperature/frequency CSV. Integrity
mismatches, incomplete required work, unexpected reboot and critical kernel
signatures fail checks. The selftest parser rejects TAP failures and all-skipped
output; full general KTAP nesting/plan validation is outside its implementation.
The [probe reader](../../src/fone_testing/reporting/evidence/probe.py) checks
lease-matched console sessions and sanitized critical fault events, including
installation faults. Workload budgets are defined in
[execution profiles](../automation/runs.md#workload-profile).

CPU rate, peak temperature, duration, throughput, retransmits, drops and diagnostic
I²C/battery findings are observations without performance thresholds. Functional
power assertions and critical fault checks retain their own pass criteria.
Numeric metric keys include the workload profile to separate different settings.
Values must be finite and retain units and source timestamps. Temperature peaks
are calculated before export; CSV/SVG attachments retain the time series.

A performance gate requires defined repetition, warm-up, baseline variation and
effect size. Record cooling, initial temperature, CPU policy, background load and
network-peer conditions when interpreting measurements.

## Evidence

Attach selected JSON, text, CSV and inactive SVG through `reporting`. Register
credentials before execution. The serializer and finalizer redact known lease/env
secrets, credential-bearing fields, exception details and parameters. Automatic
stdout/stderr/log attachments and local-variable traces are disabled. The lease
may be read to register secret literals and is excluded from attachments.

Inputs must be bounded regular files. Symlinks, unsupported binary attachments,
raw UART captures, missing/orphaned attachments and active/external SVG content
are rejected. Raw UART RX/TX and `serial.jsonl` stay on the lab host. Nightly
decodes probe/programmer streams inside the active lease and redacts them before
writing text transcripts. Rotations are joined before redaction to handle secrets
split across segments.

The renderer clears inherited credentials/CI settings before importing Allure,
disables the agent plugin, removes analytics and checks that the standalone HTML
needs no external script or style assets. Native records and evidence remain
available beside the rendered view.

The export omits fixture containers only when every setup/teardown explicitly
passed and has no steps, attachments or other diagnostic fields. Failed, skipped,
unfinished and evidence-bearing fixtures remain. `audit.json` records the omitted
file/byte counts; the source artifact retains the complete native session.
Evidence-free containers with the same test children are also combined, retaining
all their fixture records, including status-less finalizers. `audit.json` maps
the original container UUIDs and time ranges to the combined container. Containers
with errors, steps, attachments or extra diagnostic fields stay separate.

A fixture shared by several tests, such as the session fixture that collects the
evidence, is shown once: its setup beside the earliest of those tests and its
teardown beside the latest. The renderer would otherwise repeat it in every test
record. A shared fixture that did not pass stays on every test it served.
`audit.json` lists each such container with the two tests that carry it.

The standalone page has a 16 MiB limit. History is its only part that grows from
run to run. Final run diagnostics are collected after all teardown reports and
deferred checks. Their Global Attachments are limited to compact JSON/SVG;
`audit.json` lists tables and oversized diagnostics left in the complete evidence
ZIP. Each inline diagnostic is bounded to 256 KiB and their total to 512 KiB.

When the page exceeds its size limit, it is rebuilt with the newer
half of the earlier launches, repeatedly if needed, and `audit.json` records how
many launches were left out. Complete history stays in TestOps.

Nightly reporting packages collected runner metadata/logs, text diagnostics under
the DUT archive's `results/` tree, sanitized probe metadata/transcripts and native
Allure records. Test-owned diagnostic exports under `diagnostics/` are included,
including the final leased-console snapshot collected after fixture teardown.
The HTML links to `evidence/evidence-index.json` with sizes/SHA-256 and
`evidence/run-evidence.zip`. These downloads live beside `report/index.html`
in `report/evidence/`; full diagnostics are not embedded in the page.
For MCU crashes, the page shows the observed MCU version, decoded addresses and
the active thread's stack, plus a link to this download. ELF hashes, debugger and
toolchain provenance, registers, other thread stacks and capture checks remain
in `diagnostics/mcu-crashes/` inside the ZIP. A stack is shown as decoded only
when the capture confirmed that the ELF matches the running firmware.
S3 publication verifies both downloads before publishing the HTML entry point.
Firmware/tool binaries, the lease and host raw captures are excluded. Exceeding a
size limit fails explicitly.

The evidence ZIP contains files available before rendering. Publication metadata
and baseline restoration happen later and are recorded separately. HTML test
outcomes, report publication and device restoration have independent status.

## Baseline restoration

fo-lab restores the stand's pinned baseline asynchronously after lease release.
Report generation does not observe its completion. Verify restoration through
fo-lab status: a free stand, no jobs/leases/queue, successful provisioning, later
healthy checks and the expected baseline identity.

Retain the lease ID, workflow URL and end-of-job boundary with the status
snapshots. The service provisioning report does not name the completed lease,
so correlation uses this time boundary. A passing test report establishes the
candidate's test outcome; restoration requires its own recorded observation.

### Export consistency

Measurement files and run diagnostics are staged before publication. A failed
export removes its partially published metric files and records the failed final
summary as a compact diagnostic. Native sessions retain separate result inventories.
Conflicting failing/passing observations with the same history identity produce an
explicit infrastructure failure, so Allure retry grouping cannot hide the failure.
The renderer also checks the visible outcome against failed source observations.

Python measurements and the HTML renderer share
`reporting/allure/assets/metric-definitions.json`. App lifecycle evidence includes
the catalogue URL, catalogue SHA-256 and selected offer, alongside the installed
bundle's digest. Probe exports stream bounded event records; oversized, incomplete
or invalid evidence fails export rather than implying an absence of faults.
