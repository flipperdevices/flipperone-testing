# Framework result and publication contract

The framework executes atomic pytest cases and records them through the official
`allure-pytest==2.16.2` adapter. Allure Report 3.20.1 is the default English HTML
renderer. [ALLURE.md](ALLURE.md) has invocation examples, a small test example and
historical pilot evidence. JUnit, native TAP output, JSON and CSV remain useful
interchange/evidence formats; current Allure tests are not reconstructed from
JUnit or from controller phase counts.

## Execution and completion

[reporting.run](../reporting/run.py) owns a fresh native results directory,
executes pytest and generates the report by default. `--no-html` collects native
results for the CI final reporting step. The wrapper preserves failed/interrupted
exit codes; successful rendering cannot turn a failed test invocation into success.
Ordinary `assert` failures appear as failed tests, while setup/execution errors
appear as broken tests. A skip must have an explicit reason. Skipped mandatory
nightly checks and checks blocked by a prerequisite fail qualification.

The [nightly tests](../tests/nightly/test_linux.py) contain **93 actual cases**:

| Cases | Coverage |
| --- | --- |
| 63 | 21 built-in device assertions before load, after load and after reboot |
| 4 | pidfd, membarrier single/multi and rseq kernel selftests |
| 2 | Forward and reverse Ethernet transfers |
| 24 | Linux/MCU installation, identities, MCU runtime/embedded tests, tool/kernel match, workloads, health, reboot and USB return |

[tests/nightly/conftest.py](../tests/nightly/conftest.py) declares the expected
case count for each of twelve ordered completion phases. It shares one lease and
checkpoint inventory, records each actual case in `native-checks.json`, and
collects bounded evidence in fixture teardown. `summary.json` and `nightly.xml`
retain phase completion/compatibility records; phases and an overall passing
verdict are not added as duplicate native tests. Filtering, missing results,
mandatory skips, failed prerequisites and interrupted runs cannot pass.

The shared plugin records UTC execution boundaries, exit status and the emitted
result UUID manifest in `fo-run.json`. [reporting.finish](../reporting/finish.py)
validates the native sessions against that metadata before rendering. Missing
sessions/results and abnormal termination remain explicit infrastructure findings.
Keyboard interruption marks the actual current item broken; it does not retain
the successful setup status as a passing test. Preparation failure before any
test has run produces a broken infrastructure outcome, not an empty green report.
Hard process/runner loss may prevent teardown or the final report from being saved.

Use meaningful steps only for distinct operations inside one test, such as reset,
wait and reopen. Keep separate assertions as separate cases when they represent
independent device checks or kernel binaries. Do not create passing tests from
metrics, controller phases, attachments or the final verdict.

## Identity and reproducibility

History uses the full test name plus stable non-excluded parameters: report suite,
checkpoint and workload profile. `--suite` selects `FO_REPORT_SUITE`; functional
`FO_SUITE` stays available for Linux/MCU lease contracts. `fo_checkpoint(name)` or a
`checkpoint` parameter separates before/after-load/reboot assertions. Different
execution suites cannot collapse into retries of one shared contract test.
Run/build IDs, source versions and secrets are excluded from history comparison.

Keep run/attempt/lease identities, source revisions, bundle URL/SHA-256/size,
rootfs/kernel/MCU identity, tool manifest and actual workload parameters as
provenance. [resolve.py](resolve.py) verifies the selected build and bundle hash;
the controller verifies the prepared tool hashes and matching kernel revision.
Native timestamps describe actual execution, while the renderer records its own
generation time separately. Re-rendering an archive must not move the source run
into a later test-history date.

[reporting.history](../reporting/history.py) restores history from earlier completed
runs in the same repository, workflow, branch and suite, including failed runs.
It checks sealed provenance, SHA-256, chronological finite timestamps, unique
launches and finite metrics. Limits are 1000 launches, 16 MiB of history and 32 MiB
per downloaded archive. History selection/failure is recorded separately; missing
history means no prior comparison. New history artifacts have 90-day retention.
Source test identities still separate checkpoints/profiles inside that scope.

## Workloads and measurements

The current `peak-smoke` configuration is deliberately brief:

- CPU: 120 seconds on all cores with `stress-ng --cpu-method all --verify`.
- RAM: a shared 60-second budget for 45 seconds of verified VM load (two workers,
  512 MiB total) and a complete `memtester 16M 1` pass with all 18 checks.
- UFS: one private 128 MiB file, a complete write and CRC32C verified read within
  60 seconds. A completed fast cycle is not prolonged; partial verification fails.
- Ethernet: 60 seconds in each direction, requiring completed intervals and
  positive traffic. Four kernel binaries retain their native output and checks.

[dut_runner.py](dut_runner.py) saves bounded stage JSON/logs, fio/iperf JSON and
five-second temperature/frequency CSV. TAP failures and all-skipped output are
rejected; this is not a complete general KTAP nesting/plan validator. A partial
memtester pass, data mismatch, unexpected reboot or critical kernel signature is
a failure. [evidence.py](evidence.py) also checks lease-matched console sessions and
sanitized fault events, including critical faults during installation.

Performance values are diagnostic observations, **without performance thresholds**.
CPU rate, peak temperature, memory duration, fio/network throughput, retransmits,
drops and I²C/battery findings do not independently change the test verdict.
Finite native metric keys include the workload profile, so changed CPU, RAM,
storage or network settings do not silently share a performance baseline.
Temperature peaks are calculated before export; the SVG/CSV attachments preserve
the measured time series. No warning status or automatic retry is invented.

Before adding performance regression gates, define repetition, warm-up, baseline
variation and practical effect size. Record cooling, initial temperature, CPU
policy, background load and network-peer conditions. Short peak survival is not
full-memory coverage, endurance qualification or proof of sustained thermal stability.

## Safe report inputs

The shared `reporting` fixture attaches selected JSON, text, CSV and generated
inactive SVG. The serializer and final render boundary redact known lease/env
secrets, credential-bearing fields, exception details and parameters. Automatic
stdout/stderr/log attachments and local-variable traces are disabled. A lease may
be read to learn secret literals; the lease is not an attachment.

Native inputs are bounded regular files. Symlinks, unsupported/binary attachments,
raw UART captures, missing/orphaned attachments and active/external SVG content are
rejected. Raw UART RX/TX and `serial.jsonl` remain on the lab host. Nightly also
decodes retained probe/programmer streams inside the active lease and redacts
them before writing text transcripts. Rotations are joined before redaction,
so a secret split between segments is still removed. The renderer clears
inherited credentials/CI settings before importing Allure, disables its agent
plugin, removes analytics and verifies that standalone HTML needs no external
script/style assets. HTML is a view of records, never the only evidence or the
source of the qualification verdict.

Nightly's final reporting step packages collected runner logs and metadata,
all text diagnostics under the DUT archive's `results/` tree (including command
history and selftest attempts), sanitized probe metadata/transcripts, and native
Allure records. **Global Attachments** contains readable diagnostics,
`evidence-index.json` with per-file size/SHA-256 and a downloadable
`run-evidence.zip`. All are embedded in the standalone HTML published to S3;
the report artifact also contains the `evidence/` directory. No additional test
results are created. Firmware/tool binaries, the lease file and host raw captures
are excluded. Size limits fail explicitly rather than silently truncating logs.
The ZIP covers evidence available before report generation; publication metadata
and baseline restoration happen later and remain separate workflow artifacts.

## Same-job reporting and publication

All workflow test invocations use the shared wrapper. CI runs `--no-html`, then
calls the [allure-report action](../.github/actions/allure-report/action.yml) with
`if: always()` in the **same local `fone-lab` job**. No GitHub-hosted report job or
additional DUT lease is created. The action restores history, renders, publishes
and saves artifacts after ordinary test failures. It records source, render,
history and publication outcomes separately. Scheduling is disabled.

The native report artifact `allure-<suite>-<run_id>-<attempt>` is retained for 30
days. It includes `report/index.html`, sanitized native evidence, audit/history and
publication records. The existing nightly source-evidence artifact keeps its
14-day retention. [publish_report.py](publish_report.py) publishes only HTML to
`runner-logs/fo-lab-sandbox/allure/<suite>/<run_id>/<attempt>/index.html` in the
`bsb-qa-runners-crash-reports` bucket (`eu-central-1`). Different-content overwrites
are refused; `report_url` is emitted only after public HTTPS bytes match.
`QA_AWS_ACCESS_KEY_ID` and `QA_AWS_SECRET_ACCESS_KEY` are exposed only in publication.
A failed upload does not rewrite DUT results, and artifact collection still runs.

The [historical CPU120 report](reports/2026-10-15-cpu120.md) and
[archived Allure pilot](ALLURE.md#historical-pilot-evidence) retain their earlier
hardware/publication evidence. They do not validate the new native integration.
The old `report.py`, `allure_export.py` and pilot commands remain tools for those
archived artifacts; current runs emit native pytest records directly.

## Baseline restoration

The candidate and the stand's pinned restoration baseline are separate. Restoration
runs asynchronously after the job releases its lease; report generation does not
observe or certify it. [check_restore.py](check_restore.py) checks independently
archived status snapshots for a free stand, no jobs/leases/queue, a successful new
provision, later healthy checks and the original baseline identity.

Correlation is temporal because the service provisioning report does not name the
completed lease. Preserve the observed lease ID, workflow URL and end-of-job
boundary alongside both snapshots. A passing DUT report must not imply restoration
success. The manual qualification and independent restoration check both need to
succeed before enabling a schedule.
