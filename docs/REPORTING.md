# Result and evidence rules

Native pytest records supply test outcomes and timing. The reporting wrapper
preserves the execution status; rendering or upload success cannot change a
failed test invocation into a pass. See [ALLURE.md](ALLURE.md) for commands and
publication destinations.

## Execution status

Assertions produce failed tests. Setup and execution errors produce broken
tests. Skips require a reason. A mandatory qualification item that fails, skips
or has no result prevents qualification from passing.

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

## Qualification completion

[qualification.py](../tests/profiles/qualification.py) selects original domain
tests and support checks in the required order:

| Items | Coverage |
| --- | --- |
| 177 | 59 device assertions before load, after load and after reboot |
| 4 | pidfd, membarrier single/multi and rseq selftests |
| 2 | Forward and reverse Ethernet transfers |
| 8 | Wi-Fi security/band combinations, switching and AP reconfiguration |
| 42 | Installation, identities, MCU runtime/embedded tests including standalone mode, preparation, workloads, health, reboot and USB return |

[qualification_state.py](../src/fone_testing/execution/qualification_state.py)
declares expected counts for fourteen ordered phases. The pytest adapter records
each execution in `native-checks.json` and collects bounded evidence in teardown.
`summary.json` and `nightly.xml` retain phase completion records.
Completion is checked when each phase closes and at the final gate. Filtering,
missing items, mandatory skips, failed prerequisites and interruption fail the
gate.

Profile selections declare `requires` and `provides`; the adapter attaches
`nightly_requires(*names)` and `nightly_provides(*names)` to the selected items.
A provider becomes available after both its call and teardown pass. Missing, failed or
skipped providers block dependent checks with a recorded reason. Independent
checks remain runnable after a local failure.

| Prerequisite | Dependent checks |
| --- | --- |
| Verified installation, MCU write/readback and runtime identity | Candidate qualification |
| Verified standalone transition | MCU checks with Linux stopped |
| Linux restart after standalone checks | Linux-dependent checks and the MCU checks with Linux running |
| Initial Linux identity | Device checks, Wi-Fi and workload preparation |
| Verified tool bundle and workload baseline | CPU, RAM, UFS, Ethernet, selftests and kernel health |
| Initial MCU uptime | Final MCU uptime comparison |
| Verified planned reboot | After-reboot Linux/MCU checks and DUT USB return |
| Wi-Fi controller setup | Wi-Fi scenarios |

SSH exit 255 marks Linux access unavailable; MCU CLI and probe USB checks remain
independent. A boot/thermal monitoring failure stops further workloads while
read-only checks, Wi-Fi and planned reboot remain runnable. Cancellation and the
overall deadline stop remaining checks. Evidence collection has its own grace
period. Planned reboot records the current boot ID immediately before restart
so an earlier unexpected reboot cannot satisfy the check.

The workflow passes Wi-Fi setup and tool-build outcomes to qualification. Failed
Wi-Fi setup blocks its scenarios; a failed tool build fails bundle preflight and
blocks tool-dependent checks. Both fail completion. Selection, firmware
download/verification and the test environment must succeed before qualification
starts.

GitHub reruns use the creation time of the requested `GITHUB_RUN_ATTEMPT`
from the workflow-attempt API. Each attempt has a fresh budget; queueing and
preparation within that attempt still consume the 80-minute global window.
The attempt number and origin are retained in `run-origin.json`.

The three `fone_support` preparation items remain mandatory but are excluded from
product TestOps coverage. The exporter selects `test_scope=product` results and
their referenced evidence. Full HTML retains every scope. See
[TAXONOMY.md](TAXONOMY.md#preparation-framework-tests-and-run-context).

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

Candidate selection verifies build provenance and bundle hashes. The controller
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

The [workload agent](../src/fone_testing/agents/linux/workloads.py) saves stage
JSON/logs, fio/iperf JSON and five-second temperature/frequency CSV. Integrity
mismatches, incomplete required work, unexpected reboot and critical kernel
signatures fail checks. The selftest parser rejects TAP failures and all-skipped
output; full general KTAP nesting/plan validation is outside its implementation.
The [probe reader](../src/fone_testing/reporting/evidence/probe.py) checks
lease-matched console sessions and sanitized critical fault events, including
installation faults. Workload budgets are defined in
[SUITES.md](SUITES.md#workload-profile).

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

Nightly reporting packages collected runner metadata/logs, text diagnostics under
the DUT archive's `results/` tree, sanitized probe metadata/transcripts and native
Allure records. Global Attachments contains readable diagnostics,
`evidence-index.json` with sizes/SHA-256 and a downloadable `run-evidence.zip`.
These are embedded in HTML; the report artifact also contains `evidence/`.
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
