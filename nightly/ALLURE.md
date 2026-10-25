# Native Allure reporting

Allure is the default report for this framework. Ordinary pytest tests produce
native records through the official `allure-pytest==2.16.2` adapter; Allure Report
3.20.1 renders a standalone English HTML file. Current test execution does not
reconstruct results from JUnit or add aggregate phase records as extra tests.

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
identity. Product cases use `@step(...)` from `reporting.steps` for their intent
and shared component methods for operations. Distinct operations are nested
through the same `reporting.step(...)` facade; their selected evidence stays
inside the corresponding step. See [components and steps](../docs/COMPONENTS.md).
Runner USB acceptance
now lives in [flipperone-github-runner](https://github.com/flipperdevices/flipperone-github-runner).
`reporting.attach_json`, `attach_text`, and `attach(name, content, mime)`
provide the shared sanitization boundary for selected evidence.

The [nightly test module](../tests/integration/test_nightly.py) has **101 actual pytest
cases**: 21 device assertions at each of three checkpoints, four independently
reported kernel selftests, two Ethernet directions, eight Wi-Fi scenarios and 24 MCU, preparation, workload,
identity and health checks. The session fixture shares one lease and one inventory
per checkpoint. The thirteen phases in `summary.json` enforce completion order and
budgets; they do not inflate the native test count. Explicit prerequisites block
only dependent checks; unrelated checks continue after failures or local skips.
All incomplete mandatory coverage still fails qualification. Filtering out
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
The combined nightly runs daily at 03:00 UTC.

### Allure TestOps

The shared publication action also uploads the finalized, sanitized native
`$RUNNER_TEMP/allure-report/allure-results` to
[TestOps project 397](https://flipper.testops.cloud/project/397/).
Nightly, Linux/MCU smoke and framework checks use the same publication path,
including failed runs whose final report can be generated. Upload uses the
official `allurectl` 2.23.1 Linux amd64 binary, verified against its release SHA-256.
The `ALLURE_TOKEN` repository secret is passed explicitly through reusable
workflows and exposed only to the upload step.

Each launch is named by suite, GitHub run ID and attempt and tagged with the
repository and suite. GitHub's job summary links to the launch;
`testops.json` in the report artifact records the project and launch URL.
`pipeline.json` records TestOps setup/upload outcomes separately from test,
rendering and S3 results. A failed upload fails publication while S3 and artifact
steps still run. The HTML report and existing S3 history remain available.

For nightly launches, the publication step also adds four files to TestOps
**Global Attachments**: `nightly-metrics.html` (a table with units),
`nightly-metrics.json`, `nightly-metrics.csv` and `nightly-temperature.svg`.
Only recorded measurements are published; missing values are marked explicitly
and observed zeros are retained. A graph is omitted when no temperature samples
were collected. These are diagnostic attachments, not native TestOps numeric
charts or additional test cases. The launch links to the verified Allure HTML
for metric history and comparisons.

`reporting.testops_metrics` uses the public launch-attachment API, reads every
uploaded file back and checks its contents. Identical files are reused on retry;
different-content overwrites are refused. The publication record is saved as
`testops-metrics-publication.json`; `pipeline.json` records the independent
`testops_metrics` outcome.

To publish these attachments from an existing sanitized nightly artifact without
running hardware again, dispatch `testops-metrics.yml` with the source GitHub
run ID and attempt. This replay uploads only attachments and the HTML link to
the original TestOps launch; it does not upload test results again.

The report artifact is `allure-<suite>-<run_id>-<attempt>` with 30-day retention;
its HTML is `report/index.html`. The immutable S3 key is
`runner-logs/flipperone-system-tests/allure/<suite>/<run_id>/<attempt>/index.html` in
`bsb-qa-runners-crash-reports`, `eu-central-1`. Only the HTML is published to S3.
The shared settings in [report_config.py](report_config.py) supply the S3 prefix
for both links and uploads. `FO_REPORT_S3_PREFIX` overrides the root prefix; the
suite, run ID and attempt are appended automatically.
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
