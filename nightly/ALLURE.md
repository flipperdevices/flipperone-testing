# Allure 3 pilot

This pilot renders archived Linux qualification results with **Allure Report
3.20.1**. It does not replace the current nightly HTML generator, execute DUT
commands or enable scheduling. Reports and attachments remain in English.

Run it through the existing manual entry point:

```sh
gh workflow run test-linux.yml --ref codex/nightly-linux-suite -f suite=allure-preview
```

The [report-only workflow](../.github/workflows/allure-preview.yml) uses an Ubuntu
GitHub-hosted runner. It downloads four existing Actions artifacts, converts the
evidence, generates standalone reports in chronological order, publishes them to
S3 and attaches the generated results to its own workflow run.

| Source run | Purpose |
| --- | --- |
| [38725128580](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38725128580) | Failed candidate installation and kernel panic; later checks did not run |
| [38727230609](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38727230609) | Original passing profile: 1200 s CPU, 256 MiB memtester, 1 GiB fio, 120 s/network direction |
| [38740590181](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38740590181) | Passing 60 s CPU profile; original S3 publication failed before credentials were configured |
| [38746796447](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38746796447) | Passing current 120 s CPU profile and original S3 publication |

These are separate launches, each with attempt 1. They must not appear as retries
of one launch. Source timestamps, workflow links and provenance describe the
original hardware run; the pilot workflow only regenerates its presentation.

## Results and metrics

[allure_export.py](allure_export.py) converts the bounded, sanitized evidence
already consumed by [report.py](report.py). It preserves required phases, device
checkpoints, selftests and console faults. Missing mandatory results are visible
as incomplete/broken, with an explicit explanation; an installation failure must
not leave an all-green report of only the tests that happened to finish.

A completed run has 78 report records: 10 phases, 63 individual device checks,
four kernel selftests and one overall qualification verdict. These records include
both aggregate phases and their detailed checks; they are not 78 independent tests.
Phase duration is retained as a parameter because archived artifacts do not record
absolute phase boundaries. Build metadata is in `export-audit.json` and the
**Build provenance** attachment; the native Environment info panel is not populated.

Native numeric metrics cover CPU rate/peak temperature, RAM duration, fio and
Ethernet throughput, I2C recoveries, battery/status errors, drops and retransmits.
Metric keys include the workload profile identity. Changed CPU/RAM/storage/network
parameters therefore cannot silently become a performance baseline for one
another. The current 120 s profile has no earlier equivalent successful launch
in this pilot; an absent comparison is expected.

Temperature samples and selected logs remain attachments. A run's peak is
explicitly calculated before export: Allure averages multiple samples sharing a
key, so feeding raw temperature samples into a peak metric would be incorrect.
Numeric observations do not alter the qualification verdict. No new performance
thresholds or automatic retries are enabled.

Allure 3.20.1 supports generic metrics and history in its native reader/UI:
[input contract](https://github.com/allure-framework/allure3/blob/v3.20.1/packages/core-api/src/metrics.ts),
[aggregation](https://github.com/allure-framework/allure3/blob/v3.20.1/packages/web-awesome/src/stores/metrics.ts),
[metric quality gates](https://github.com/allure-framework/allure3/blob/v3.20.1/packages/core/src/qualityGate/rules.ts).
Its test statuses remain fixed; diagnostic observations are not represented as
an invented warning status or an infrastructure error.

## Reproduction and publication

The generator dependency and transitive dependencies are pinned in
[allure/package-lock.json](allure/package-lock.json). CI uses Node.js 24.

```sh
npm ci --prefix nightly/allure --ignore-scripts
python3 nightly/allure_pilot.py \
  --inputs test-results/allure-inputs \
  --output test-results/allure-pilot \
  --publication-run-id REPORT_WORKFLOW_RUN_ID --publication-attempt 1
```

The input directory contains one subdirectory per source run ID. The output
directory must be empty. `pilot.json` records the report hashes, source run links
and intended publication URLs; history is generated only from these real runs.

Only generated reports/results/history are attached. Raw source artifact trees,
UART captures, lease credentials and tar archives are not published. The runtime
disables Allure's agent plugin and removes the pinned template's analytics block
from standalone HTML. AWS credentials are available only in the publisher step.

Each standalone HTML uses a separate immutable key:
`runner-logs/fo-lab-sandbox/linux-allure-preview/<source_run>/<pilot_run>/<attempt>/index.html`.
The existing conditional publisher refuses different-content overwrites and
verifies public HTTPS bytes before exposing a URL. Original qualification reports
are preserved.

## Pilot validation

[Pilot workflow 38757311721](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38757311721)
succeeded on 15 October 2026 at commit `974cbf1`. Only the GitHub-hosted report
job ran; `linux` and `nightly` were skipped. Allure 3.20.1 ran on Node 24.21.0.

| Published report | Result |
| --- | --- |
| [Current 120 s profile](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/linux-allure-preview/38746796447/38757311721/1/index.html) | 78 passed records; 12 metrics |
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

This validates Allure as a report option. Automatic generation from future nightly
runs, persistent history across workflows and measured performance thresholds
remain follow-up integration work. The original report and disabled schedule
remain unchanged.
