# Native Allure reporting

Allure is the default report for this framework. Ordinary pytest tests produce
native records through the official `allure-pytest==2.16.2` adapter; Allure Report
3.20.1 renders a standalone English HTML file. Current test execution does not
reconstruct results from JUnit or add aggregate phase records as extra tests.
The earlier artifact-conversion pilot is retained below as historical evidence.
The [native framework validation](reports/2026-10-15-native-allure.md) records the
successful local fake runs, public report verification and stand cleanup.

## Run and inspect a test

Install the pinned Python dependency and locked Node dependencies. CI uses Node 24
and an isolated Python environment with the container's labgrid packages available.

```sh
python3 -m pip install -r requirements-test.txt
npm ci --prefix nightly/allure --ignore-scripts
python3 -m reporting.run --suite local-unit --results test-results/local-unit -- tests/unit -q
```

Use a new results directory for each execution. The wrapper writes native records
to `<results>/allure-results`, completion metadata to `fo-run.json`, and the report
to `<results>/allure-report/report/index.html`. A test failure keeps its nonzero
pytest exit code even if the report renders successfully. This unit-test command
uses no DUT. Hardware suites still require an explicitly prepared lease.

For example, an atomic test checks one observable condition and attaches only the
small piece of evidence useful for diagnosing it:

```python
import pytest

@pytest.mark.fo_checkpoint("after-stress")
def test_boot_identity_is_unchanged(reporting):
    expected = "example-boot-id"
    observed = "example-boot-id"
    reporting.attach_json("Boot identity", {"expected": expected, "observed": observed})
    assert observed == expected, "Unexpected reboot during workloads"
```

This example is runnable without hardware; a real fixture supplies the observed
identity. A simple assertion needs no step wrapper. Use `with reporting.step(...)`
when a test has distinct operations worth inspecting, such as **reset**, **wait for
USB re-enumeration**, and **reopen the same leased CLI**. The opt-in
[test_usb_reenumeration.py](../tests/hw/test_usb_reenumeration.py) demonstrates that
pattern. `reporting.attach_json`, `attach_text`, and `attach(name, content, mime)`
provide the shared sanitization boundary for selected evidence.

The [nightly test module](../tests/nightly/test_linux.py) has **93 actual pytest
cases**: 21 device assertions at each of three checkpoints, four independently
reported kernel selftests, two Ethernet directions and 24 MCU, preparation, workload,
identity and health checks. The session fixture shares one lease and one inventory
per checkpoint. The twelve phases in `summary.json` enforce completion order and
budgets; they do not inflate the native test count. A prerequisite failure blocks
later checks with an explicit reason and fails qualification. Filtering out
mandatory nightly cases, skipping one, or interrupting execution cannot pass.

## Identity, measurements and history

A test history identity includes its full pytest name and non-excluded parameters,
including the stable report suite, checkpoint and workload profile. Parametrized
cases also retain their pytest case ID, so values with the same
display representation (for example two byte strings) remain separate tests. The
wrapper's `--suite` sets `FO_REPORT_SUITE`; it preserves functional `FO_SUITE`, which existing
Linux/MCU tests use to select their lease contract. Run/build IDs and component
versions are provenance rather than comparison keys; secrets are excluded and
redacted. A marker `fo_checkpoint(name)` overrides the session checkpoint; a
parametrized `checkpoint` is also supported. Use `--fo-workload-profile` to identify
a workload configuration. The nightly launcher derives this from its parameters.

The same test at `before`, `after-stress` and `after-reboot` has separate history.
MCU and Linux executions of shared contract tests also stay separate. Repeating
the same suite/profile/checkpoint with a new run ID retains its history identity.

Native numeric metrics contain finite values with units and source timestamps.
Profile-prefixed keys prevent 60-, 120- and 1200-second CPU profiles from becoming
one performance baseline. Throughput, bogo-ops, temperature, I²C/battery findings,
drops and retransmits are diagnostics; no performance quality gate is enabled.
Temperature CSV/SVG attachments retain the measured time series. Peak temperature
is calculated explicitly instead of passing samples to Allure's average aggregator.

[reporting/history.py](../reporting/history.py) restores earlier history artifacts
for the same repository, workflow, branch and suite. Selection can include failed
launches. It validates provenance, checksum, chronology and finite measurements,
limits history to 1000 launches/16 MiB, and saves a new sealed history artifact
for 90 days. Missing history is reported as an empty comparison; transport failures
are recorded separately. It does not borrow a baseline from another branch.
Local rendering can consume a previous `history/history.jsonl` via `--history`.

## CI publication and safe evidence

CI runs the wrapper with `--no-html`. Its final
[allure-report action](../.github/actions/allure-report/action.yml) runs with
`if: always()` inside the **same local `fone-lab` job**. It restores history,
merges/sanitizes native sessions, renders the report, publishes HTML, then preserves
report and history artifacts. There is no additional DUT lease or GitHub-hosted
report job. Hard runner loss or job timeout can still prevent final steps.
Scheduling remains disabled.

The report artifact is `allure-<suite>-<run_id>-<attempt>` with 30-day retention;
its HTML is `report/index.html`. The immutable S3 key is
`runner-logs/fo-lab-sandbox/allure/<suite>/<run_id>/<attempt>/index.html` in
`bsb-qa-runners-crash-reports`, `eu-central-1`. Only the HTML is published to S3.
The bucket's existing 30-day lifecycle also applies to these HTML objects.
The publisher refuses different-content overwrites and exposes `report_url` only
after anonymous HTTPS retrieval matches the uploaded bytes. `publication.json`,
`publication-summary.md` and `pipeline.json` retain the separate outcomes. A
publication failure does not rewrite test results; the artifact step still runs.

AWS credentials are scoped to publication. The renderer clears inherited
credentials/CI environment before loading Allure, disables the agent plugin and
removes analytics/external script assets from the standalone HTML. Automatic
stdout/stderr/log attachment capture and local-variable trace capture are disabled.
Known lease and environment secrets are scrubbed from records, exceptions,
parameters and allowed JSON/text/CSV/SVG attachments. Symlinks, oversized files,
unreferenced attachments, raw UART captures and active/external SVG content are
rejected. Raw UART RX/TX stays on the lab host. Nightly exports decoded,
redacted diagnostic transcripts from the active lease, alongside sanitized events.
Its **Global Attachments** tab embeds all collected text diagnostics, an indexed
`run-evidence.zip` download and per-file checksums; see the
[complete evidence contract](REPORTING.md#same-job-reporting-and-publication).

`fo-run.json` records execution boundaries, pytest exit status and the emitted
result UUID manifest. Final rendering checks that evidence is complete; a missing
session, lost result or abnormal exit cannot leave an all-green report. An
interrupted actual pytest item is broken, with its nonzero exit status preserved.
An explicit infrastructure outcome explains execution failures that lack a native
failed case. DUT qualification, rendering/publication, and externally observed
baseline restoration remain separate results. See [REPORTING.md](REPORTING.md).

## Historical pilot evidence

The four archived source runs below predate native pytest reporting. The pilot
used [allure_export.py](allure_export.py) to convert their bounded evidence. A
completed archived run produced **78 report records**, including aggregate phases
and an overall verdict; those were not 78 independent tests. The native 82-case
suite uses a different record model. Archived phase durations remain parameters
because absolute phase boundaries were not available.

| Source run | Historical purpose |
| --- | --- |
| [38725128580](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38725128580) | Failed installation and kernel panic; later checks did not run |
| [38727230609](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38727230609) | Passing 1200 s CPU, 256 MiB memtester, 1 GiB fio, 120 s/network direction |
| [38740590181](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38740590181) | Passing 60 s CPU; original S3 publication failed before credentials were configured |
| [38746796447](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38746796447) | Passing 120 s CPU and original S3 publication |

These are separate chronological launches, each with attempt 1. Source timestamps
and links identify the original hardware executions, not later rendering time.
The retained manual `suite=allure-preview` path regenerates these archives; its
current workflow uses a local fake place. It writes separate
`linux-allure-preview/<source_run>/<pilot_run>/<attempt>/index.html` keys, preserving
the historical qualification reports. It does not exercise real hardware.


[Pilot workflow 38757311721](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38757311721)
succeeded on 15 October 2026 at commit `974cbf1`. Only the GitHub-hosted report
job ran; `linux` and `nightly` were skipped. Allure 3.20.1 ran on Node 24.21.0.

| Published report | Result |
| --- | --- |
| [Historical 120 s profile](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/linux-allure-preview/38746796447/38757311721/1/index.html) | 78 passed records; 12 metrics |
| [60 s profile](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/linux-allure-preview/38740590181/38757311721/1/index.html) | 78 passed records; 12 metrics |
| [Original 1200 s profile](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/linux-allure-preview/38727230609/38757311721/1/index.html) | 78 passed records; 12 metrics; prior installation failure in test history |
| [Failed installation](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/linux-allure-preview/38725128580/38757311721/1/index.html) | 1 passed, 2 failed, 11 broken; no fabricated performance samples |

All four anonymous HTTPS requests returned HTTP 200, `text/html; charset=utf-8`
and inline content disposition. Their bytes and SHA-256 hashes matched the
[Actions artifact](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38757311721/artifacts/11984560791)
and publication manifests. The archived workflow-summary Markdown contains all
four matching URLs; publication, artifact upload and summary steps succeeded.
The private GitHub summary UI was not visually inspected.

Browser checks confirmed native performance rows, diagnostic findings and the
temperature graph attachment in the public current-profile report, plus explicit
failure/incomplete results in the public failed report. The local same-profile
installation check showed the previous failed launch under History, not Retries.
All four real launches are retained chronologically; unlike workload profiles do
not produce misleading metric deltas. Absolute phase times are absent in archived
evidence, so individual phase duration/history dates may display `unknown`; their
recorded durations remain visible in Parameters.

Local validation: **133 pytest tests and 131 subtests passed**, including 11 new
exporter tests; all three relevant workflows passed actionlint. The existing
process-shutdown test required running outside the macOS sandbox after a denied
process-group signal. Full checks and public hashes are recorded in
[the validation evidence](reports/2026-10-15-allure-pilot.json).

The pilot demonstrated archived conversion, metrics and history. Its recorded
GitHub-hosted execution describes that historical workflow only; current framework
reporting runs in the existing local job. These results do not claim live validation
of the new native integration. Scheduling remains disabled.
