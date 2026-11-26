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
[known issues](../../tests/product/known_issues.py) and linked to its report.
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
| [Profile descriptor](../../tests/profiles/qualification.py) and test markers | Selected checks, parametrization, checkpoints, and prerequisites |
| [Pytest collection](../automation/runs.md#inspect-selected-tests) | Resolved items for the requested selection, before execution |
| `fone-run.json` and native Allure results | Execution boundaries, item results, parameters, and evidence |
| `native-checks.json` for qualification | Expected phase counts, recorded checks, dependencies, and blocking reasons |
| `summary.json` and `nightly.xml` for qualification | Phase completion; the JSON also records workload parameters and budgets |

Compare selection with actual execution when assessing a run.
A collected item has no execution result until it runs.

## Qualification completion

The completion gate evaluates this execution profile. The release owner makes
release decisions under the [release cycle](../release/cycle.md), including
accepted limitations during hardware stabilization. A release exception preserves
the failed or incomplete profile result.

The [profile descriptor](../../tests/profiles/qualification.py) selects domain
and preparation checks. [Completion policy](../../src/fone_testing/execution/qualification_state.py)
defines expected phase completion.
The adapter records execution in `native-checks.json`; the controller
retains phase outcomes in `summary.json` and `nightly.xml`.
All mandatory items must complete: pass, or end as an expected failure of a
reported defect. Filtering, missing items, mandatory skips, preparation failures,
and interruption fail the completion gate. Candidate installation or write/readback
verification failure also stops further hardware cases; unprepared hardware is
never exercised merely to produce more testcase failures. Diagnostics still run.

Linux tests require 240 executions, including 18 `functional-features` cases,
two real `user-update` cases and one `removable-file-integrity` case.
MCU tests require 26 executions. Each job records its own phase counts and must
satisfy its own completion gate. The combined local profile retains 262 executions.
Across the split profiles, installation and continuity observations repeat because
the jobs use separate leases. Together they cover all 122 product variants.

Every functional or user-update case re-reads live Linux build/kernel/profile
and MCU identity before its action. A mismatched image fails that case's setup
even when SSH is available. No earlier install verdict substitutes for the
current identity observation. Profile scenarios restore the original candidate
before the next case; user-update targets are pinned to that candidate's rootfs.

SD verification is always selected. An explicit `FONE_NIGHTLY_REMOVABLE_MOUNT`
(an absolute path; a relative one is refused) selects an existing removable mount; otherwise `storage.py removable` discovers one
unambiguous SD filesystem, reuses its mount or temporarily mounts it in a private
namespace. No SD card visible to the DUT is an accepted resource skip, recorded
as `skipped` with `unavailable_resource` and `skip_reason` in native checks and
`skipped_checks` in its phase summary. This is the only accepted ordinary skip;
it does not count as a passed storage check. Present but unusable/ambiguous media,
an invalid explicit mount, CRC, transport and cleanup failures still fail the gate.
No stage formats or repartitions storage.

Profile selections declare `requires` and `provides`; the adapter attaches
`nightly_requires(*names)` and `nightly_provides(*names)` to the selected items.
These markers document the execution plan. Provider call and teardown outcomes
are recorded as diagnostics; they never gate another testcase. Each operation
validates the inputs and resources it actually needs. An identity assertion or a
provider cleanup failure therefore cannot suppress unrelated feature checks.

SSH exit 255 discards the cached Linux address. The next Linux case attempts
bounded state-only readiness and reloads the lease. Standalone MCU cases likewise
require verified CPU-off readiness. A failed acquisition fails that case's setup;
later cases retry instead of inheriting its outcome. No readiness retry flashes
firmware or resets workload baselines.

Each workload requires its own successful on-device baseline, matching boot ID,
and readable thermal sensors. A previous monitoring failure does not itself veto
another stage; unavailable monitoring fails that stage before load starts.
The stage scenarios enforce an upper temperature only when an explicit limit is
supplied: the `max_temp_mc` field of the command plan for a tool launch, of the
request for the other stages. The qualification profile leaves both unset
(`WORKLOAD_PARAMETERS` has no such key). Temperature measurements alone are not
a thermal safety verdict.
Every stage scenario stops the load when its controller is gone: SIGTERM,
SIGINT and SIGHUP set a stop flag, and a stdout reader that vanished (the SSH
client died) trips its lease. Either ends the running process group and leaves
the stage `interrupted`. The lease is `diagnostics.lease` of the stage's
[reply envelope](#scenario-replies) only and never appears in a file under
`results/`; see [DUT API](dut-api.md#stop-flag-and-lease).
Cancellation and the overall deadline prohibit further
operations; deadline exhaustion is a setup failure, not a skip. Evidence collection has its own grace
period. Planned reboot records the current boot ID immediately before restart
so an earlier unexpected reboot cannot satisfy the check.

The workflow passes Wi-Fi setup and tool-build outcomes to qualification. Failed
Wi-Fi setup and tool-build outcomes remain diagnostics; each Wi-Fi scenario
acquires its own controller resources and tool installation validates the actual
bundle. Missing resources fail their own cases rather than producing cascade
skips. A failed bundle preflight remains a mandatory failure. Selection, firmware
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

History uses the full test name and stable non-excluded parameters: report suite,
checkpoint and workload profile. Parameterized cases also retain their pytest
case ID so equal display representations do not merge distinct variants.

Profiles execute the original domain methods, preserving their `fullName` and
`testCaseId`. Repeated checkpoints share a case identity and have separate
history IDs. The internal `_fone_profile_case` selection index is removed from
native result parameters before history calculation and export; reordering
profile selections does not change a case's history.

- Wrapper `--suite` sets `FONE_REPORT_SUITE`, the report/history scope.
- Functional `FO_SUITE` selects the Linux/MCU lease contract.
- `fone_checkpoint(name)` or a `checkpoint` parameter distinguishes observations at
  different stages.
- `--fone-workload-profile` identifies workload settings; the nightly launcher
  derives it from the configured parameters.
- Run/build IDs, source versions and secrets are excluded from history comparison.

Renaming a test or moving its source path can start a new history identity. Keep
identities stable when the checked contract is unchanged. Retain run, attempt,
lease, source revisions, bundle URL/hash/size, rootfs/kernel/MCU identity, tool
manifest and workload settings as provenance.

Candidate selection verifies build provenance and bundle hashes. The candidate
lists every profile the lab installs (`linux.profiles`: Desktop, Router and
TV-Media-Box); Desktop is the one it boots. A bundle without one of their packs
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

The [stage scenarios](../../src/fone_testing/scenarios/) (`health.py`,
`storage.py`, `kselftest.py` and `launcher.py`) save stage JSON/logs, fio/iperf
JSON and sampled temperature/frequency CSV. Integrity
mismatches, incomplete required work, unexpected reboot and critical kernel
signatures fail checks. The selftest parser rejects TAP failures and all-skipped
output; full general KTAP nesting/plan validation is outside its implementation.

The report contract of the DUT `results/` tree is its file names plus the fields
the report reads. `memory.json` no longer has `vm_stress` and `integrity`, and
`network-server.json` no longer has `iperf3`; the raw data stays in
`memory-stress.json`, `memory-stress.log`, `memory.log` and
`network-server.log`. The file names and their history copies are unchanged.

Stage files keep their own shape: `status` (`pass` or the failing stage
status) and flat fields. The stage document travels to the host as the `value`
of the stage's [reply envelope](#scenario-replies); the lease is the envelope's
`diagnostics.lease` and a launch's command steps are its `steps`, never part of
a stage file. `started_at` in a stage file is the stage's own start, taken
before history rotation; a command result that carries its own start, such as
`memory-stress.json`, keeps that later time. A launch stage file takes `argv`,
`timeout_seconds` and `returncode` from its last command only when the whole
plan completed: an interrupted launch, or one that timed out or failed, has
none of them, since its body never returned a command result. Nothing on the
host reads these fields.

Host verdicts: `memory.json` and `network-server.json` carry `host_verdict`
(`memtester`, `iperf3-server`). Their `status: pass` means only that the tools
ran to completion on the DUT. The case verdict is the host's: the memtester
log and the server's iperf3 JSON return in the launcher reply, and the host
parsers judge them in the steps `Verify the complete memtester pass on the
host` and `Wait for the iperf3 server on the DUT to finish successfully`. Anyone
reading these stage files directly must not take `pass` as the case result: an
incomplete memtester pass or an iperf3 error report leaves `status: pass` in the
file while the host fails the case. A failed vm load, a non-zero exit code, a
timeout or a monitoring failure still fail on the DUT as before.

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

## Scenario replies

Every scenario file on the DUT answers with one reply envelope, the last line of
its stdout, and the host reads it with one parser
([`dut.scenarios`](dut-api.md#reply-envelope)):

| Key | Content |
| --- | --- |
| `status` | `passed` or `failed` |
| `value` | The scenario's result: a product or profile observation, a Wi-Fi join's connections, a stage's stage document. A failed stage still carries its stage document (a refused one only its `status`, `error` and, when known, `stage`); every other failed reply has `null` |
| `error` | `null` when passed; a non-empty text when failed |
| `error_code` | Only on a failed reply, and optional there: one code of the table below |
| `diagnostics` | Always an object, for example Wi-Fi's `stage`, a product scenario's `cleanup_error`, a stage's `lease` |
| `steps` | Always a list: the actions the scenario performed, which the host replays as report steps |

No other key is accepted. A held Wi-Fi join is `status: passed` with
`value.held: true`. A listener's ready line `{"event": "ready", "port": N}`
comes before the reply and is never an envelope.

The reserved network peer of the USB-NCM link case is not a DUT scenario and
keeps its flat reply: the lab peer answers with its own helper, one JSON object
with its own `status`, whatever source it is sent. The host reads it as before
the envelope ([`NetworkLinks.peer`](dut-api.md#reply-envelope)); an envelope
printed by `network_link.py` on a peer would be harmless and is not relied on.

The exit code goes with the status: 0 for `passed`, 1 for `failed` and 2 for a
refusal (a wrong argv or request; nothing was started). Exit 2 goes with
`error_code: refused` and `refused` only with exit 2. A failed reply with exit
124 is accepted only from a call with an outer `budget`, which GNU `timeout`
ended. A reply that is not an envelope, a missing reply, and an exit code that
contradicts the status or the refusal are protocol errors: exactly `Failure`, also for a caller
that collects failed replies. The guard codes 95, 96 and 97 never reach the
parser, and exit 255 is a lost SSH connection.

A failed reply raises exactly `Failure`, with the caller's message template
(default `<label>: <error>`; at exit 124 the error reads `timed out after
<budget> s on the DUT: <error>`) and the envelope as `.reply`. A caller maps a
code to its own exception with `errors=`, at exit 1 only. The closed set of
codes:

| `error_code` | Produced by | Host exception |
| --- | --- | --- |
| `refused` | Any scenario file: a wrong argv, or a request that is not one JSON object or names a key the file does not read (exit 2). A stage request that breaks its rules | `Failure`; exit 2 is never mapped |
| `interrupted` | The first SIGTERM while the body of a product or profile scenario runs (`_panel.serve`, `_profile_volume.serve`); one that lands in its cleanup (after the body already failed, or in `volume()`'s release) is reported as that cleanup's error, without a code, and the cleanup goes on as far as it can. A stage's stop signal or lost lease | `Failure` |
| `timeout` | A stage command past its bound, or a launch past its budget | `Failure` |
| `missing_dependency` | A stage whose required executable is missing | `Failure` |
| `missing_removable` | `storage.py removable` when no SD card is visible to the DUT; its stage file keeps `status: missing_removable` | `RemovableStorageUnavailable` for `storage-removable` only, which the case records as a skipped resource; `Failure` for any other stage |
| `load_monitoring_failed` | Any stage whose telemetry monitor failed; it takes precedence over the stage's own status, and the monitor's error is the reply's `error` | `LoadMonitoringFailed` (`Workload monitoring failed: <error>`) for every stage |
| `hello_app_close_timeout` | `apps_lifecycle.py` when the Hello app stayed alive after Close and its cleanup passed | `HelloAppCloseTimeout` for `apps-lifecycle` only |

The stage statuses `error` and `fail` give a failed reply without a code.
Wi-Fi alone collects a failed reply (`check=False`) to write its `wifi-*.json`
and attachment before its verdict; every other caller raises.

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
run to run: when the page exceeds the limit, the report is rebuilt with the newer
half of the earlier launches, repeatedly if needed, and `audit.json` records how
many launches were left out. Complete history stays in TestOps.

Nightly reporting packages collected runner metadata/logs, text diagnostics under
the DUT archive's `results/` tree, sanitized probe metadata/transcripts and native
Allure records. Global Attachments contains `evidence-index.json` with
sizes/SHA-256 and a downloadable `run-evidence.zip`; the archive holds the only
copy of each diagnostic. Both are embedded in HTML; the report artifact also
contains `evidence/`.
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
