# Allure Reports and Publication

Allure Pytest writes native results; Allure Report renders a standalone
English HTML file. Dependency versions are pinned in [pyproject.toml](../../pyproject.toml)
and the [report package lock](../../src/fone_testing/reporting/allure/assets/package-lock.json).
Pytest supplies case outcomes and timing;
qualification phases and measurements are recorded as supporting data.

## Local execution

Install the Python package and locked report dependencies. Node must satisfy
the [report runtime requirements](../../src/fone_testing/reporting/allure/assets/package.json).
The [report action](../../.github/actions/allure-report/action.yml) defines CI setup.

```sh
python3 -m pip install -r requirements-test.txt
npm ci --prefix src/fone_testing/reporting/allure/assets --ignore-scripts
python3 -m fone_testing.reporting.allure.run --suite local-framework \
  --results test-results/local-framework -- tests/framework -q
```

Use a fresh results directory for each execution. The wrapper writes:

| Path under the results directory | Contents |
| --- | --- |
| `allure-results/` | Native pytest results, fixtures and attachments |
| `allure-results/fone-run.json` | Execution boundaries, pytest exit status and result UUIDs |
| `allure-report/report/index.html` | Standalone report |
| `allure-report/report/evidence/` | Separate full diagnostic ZIP and its file index for Nightly reports |

The framework command uses no hardware. Managed product runs require an existing
lease; the local device baseline uses explicit SSH access. Commands and limits
are listed in [execution profiles](runs.md). `--no-html` collects native
records for later rendering. Rendering preserves a failed or interrupted pytest
exit status.

Qualification exports its final summary and measured diagnostics at pytest session
completion, after teardown and deferred console checks. Small JSON/SVG summaries
appear in Global Attachments for the run; complete tables and large diagnostics
remain in the evidence ZIP. The latest successful console snapshot is canonical;
a failed newer capture invalidates it instead of presenting the older one as final.

## Test authoring

Use `@allure.title` for case names, native Epic/Feature/Story decorators for
requirement associations, and `fone_metadata` for Engineering View. Use the
`reporting` fixture to attach selected JSON, text, CSV or inactive SVG evidence.
Shared operations and assertion helpers use `fone_testing.runtime.steps.step` or
`reporting.step` inside the case. Every test reports its own steps and keeps its
assertions inside them. See [pytest metadata](../reference/pytest-metadata.md) and
[DUT API and fixtures](../reference/dut-api.md#report-steps).

History includes the full test name and stable parameters for suite, checkpoint
and workload profile. Run IDs and source versions are provenance. See the
[identity rules](../reference/result-contract.md#identity-and-history) before changing test paths,
function names or comparison parameters.

## CI reporting

Workflows collect with `--no-html`. The
[allure-report action](../../.github/actions/allure-report/action.yml) runs with
`if: always()` in the same local `fone-lab` job. It restores history, validates
and sanitizes native sessions, renders HTML, exports product results, publishes
and saves artifacts. It uses the job's existing resources. Runner loss or job
timeout can prevent final reporting.

`pipeline.json` records source execution status, dependency installation,
history, rendering, and TestOps export/upload outcomes. S3 publication is recorded
in `publication.json`; the GitHub job summary links to the report and shows
reporting step outcomes. Publication errors fail the publication step while
preserving the test records. Artifact collection runs after ordinary reporting errors.

When an MCU crashes, the GitHub Actions job summary lists the affected test,
fault type, MCU version and recovery outcome when available. Each **Stack trace**
link opens that incident’s sanitized text directly in the browser. The file
includes decoded frames only when fo-lab verified the symbols against the
running MCU. Otherwise it shows available addresses and the capture limitation.
The verified Allure page, diagnostics ZIP and file index remain available below.
If S3 publication fails, use the GitHub artifact link to download the report
and sanitized evidence. The failed case keeps its verdict after recovery.

| Artifact | Retention / contents |
| --- | --- |
| `allure-<suite>-<run_id>-<attempt>` | 30 days; HTML, sanitized native records, evidence and publication metadata |
| Allure history artifact | 90 days; sealed history for the workflow/branch/suite |
| Nightly source-evidence artifact | 14 days; collected runner and DUT diagnostics |

## TestOps upload

The action exports product records into
`$RUNNER_TEMP/allure-report/testops-results`. The exporter selects
`test_scope=product` results and copies their referenced fixture containers and
attachments. The complete HTML report retains preparation and framework outcomes.

Upload targets [TestOps project 397](https://flipper.testops.cloud/project/397/)
and uses the SHA-256-verified `allurectl` Linux amd64 binary pinned in the
[report action](../../.github/actions/allure-report/action.yml). Reusable
workflows pass the `ALLURE_TOKEN` repository secret explicitly. The token is
scoped to the operations that require TestOps access.

Launch names contain suite, GitHub run ID and attempt; tags contain repository
and suite. The GitHub job summary links to the launch. `testops.json` records the
project and launch URL; `pipeline.json` records export, uploader setup and upload
outcomes. Failed test runs can be uploaded when final rendering succeeds.

## Start a profile from TestOps

Product workflows accept optional `ALLURE_JOB_RUN_ID` and `ALLURE_USERNAME`
service inputs. Leave them empty for GitHub manual runs. Reusable workflows pass
them to the report action, which gives the context to the final `allurectl upload`.
Results from a TestOps-triggered run return to its existing job run and launch.

| Workflow | Product profile inputs |
| --- | --- |
| `test-linux.yml` | `suite=smoke`, `baseline`, `wifi` or `features` |
| `test-mcu.yml` | `mcu_state=mcu` or `mcu-standalone` |
| Linux tests (`nightly-linux.yml`) | Optional `build_number`, `linux_update_source_build`, `network_links_json` |
| MCU tests (`nightly-mcu.yml`) | Optional `build_number` |
| Release Candidate (`release-candidate.yml`) | Optional RC `build_number`, `linux_update_source_build`, `network_links_json` |
| `test-features.yml` | Standalone `scope`, target `linux_update_build`, optional older `linux_update_source_build`, `network_links_json` |

Nightly runs both workflows for one pinned bundle. The Linux and MCU jobs
publish separate Allure reports and retain separate artifacts. Each reports
its selected firmware in the GitHub job summary and its verified installation
in the native Allure results. The Linux job includes the mandatory 13-case
`functional-features` tail. Each feature case verifies the current Linux and
MCU identities against the selected candidate. Scheduled runs and empty resource inputs use repository variables
`FONE_LINUX_UPDATE_SOURCE_BUILD` and `FONE_NETWORK_LINKS_JSON`. The update source
is optional: without it the newest older published build is used. Other missing resources
produce visible case failures or setup errors; they do not narrow the profile.
The update target is the selected candidate's rootfs build, not the bundle number.

Release Candidate runs the same Linux and MCU profiles on one published
`release-candidate` bundle. Leave `build_number` blank to select the latest
successful RC or pass a Buildbot update-bundle number to repeat a specific RC.
The resolver checks the release's pinned revisions against the published manifest.
The two uploads from a TestOps dispatch use its originating job run.

These jobs run the complete selected profile. TestOps case selection and rerun
selection do not narrow execution. The wrapper's `--full-profile` removes
`ALLURE_TESTPLAN_PATH` from the child pytest environment.
The [result contract](../reference/result-contract.md#qualification-completion)
defines profile completion.

The report action queries the GitHub run API for the caller's `workflow_id` and
sets `ALLURE_JOB_UID` to `<owner>/<repo>/actions/workflows/<workflow_id>`. This
identifies the dispatchable workflow even when a reusable workflow executes the
tests. `testops.json` records that UID, the actual job-run ID and the launch URL.
An upload into a job run different from `ALLURE_JOB_RUN_ID` is an error.
`pipeline.json` records context resolution as `testops_context`.

Configure the external integration after the workflow revision is available in
GitHub:

1. Connect the GitHub integration to the TestOps project using a GitHub token
   with access to this repository and Actions read/write permission. The
   repository's `ALLURE_TOKEN` is the separate credential for result upload.
2. Run the workflow from GitHub, verify its upload and close the launch so TestOps
   creates or updates its automated cases and workflow-backed Job.
3. In that Job, select the GitHub integration and enable **Job can be used to run
   tests**. Add Branch as the first parameter and set it to the test-code revision.
   Configure the profile inputs
   from the table; Branch is GitHub's dispatch `ref`, not an additional YAML input.
4. Use **Update job from the build server** to sync the inputs. Repeat the sync
   when the dispatch contract changes.
5. Start the Job from TestOps and verify that the GitHub run and returned results
   belong to the originating launch.

To include Release Candidate in [Flipper One / RC](https://flipper.testops.cloud/testplan/444/executors),
add the automated qualification cases after the initial upload and assign them
to the Release Candidate Job in the plan's **Executors** tab.

TestOps supplies the service parameters.
See the [GitHub Actions integration contract](https://docs.qameta.io/reference/integrations/ci-systems/github/).

## TestOps measurement attachments

Nightly publication also attaches the recorded measurements:

- `nightly-metrics.html`: table with units.
- `nightly-metrics.json` and `nightly-metrics.csv`: measured values.
- `nightly-temperature.svg`: temperature graph when samples exist.

Missing measurements are explicit and observed zeros are retained. These files
are launch attachments. The launch links to the verified HTML report for metric
history. The metrics publisher reads uploads back and checks their bytes, reuses
identical files, and refuses different-content overwrites. It records the result
in `testops-metrics-publication.json` and `pipeline.json`.
New reports suffix these attachment names with `-<run_id>-attempt-<attempt>`
before the extension. Reruns can share a launch without overwriting previous
measurements. Replay uses the attempt saved in `audit.json`, independent of the
publishing workflow's attempt. Older saved reports retain their original names.

## S3 publication

The publisher uploads the standalone HTML to bucket
`bsb-qa-runners-crash-reports`, region `eu-central-1`, under:

```text
runner-logs/flipperone-system-tests/allure/<suite>/<run_id>/<attempt>/index.html
```

[config.py](../../src/fone_testing/reporting/allure/config.py) defines the defaults.
`FONE_REPORT_S3_PREFIX` overrides the root prefix; suite, run ID and attempt are
appended. The publisher's explicit `--prefix` overrides the complete prefix.
Different-content overwrites fail. `report_url` is emitted after anonymous HTTPS
retrieval matches the uploaded bytes. `publication.json` and
`publication-summary.md` record the outcome.

`QA_AWS_ACCESS_KEY_ID` and `QA_AWS_SECRET_ACCESS_KEY` are scoped to publication.
S3 contains the HTML and the separate `evidence/run-evidence.zip` and
`evidence/evidence-index.json` downloads under the same run/attempt prefix.
The page links to these files without embedding them. Crash runs also publish
`evidence/mcu-crash-<n>.txt` for each incident, numbered from 1 in summary order.
All evidence files are checked
against the generator's size/SHA-256 inventory, conditionally uploaded and
verified through anonymous GET before the HTML is published. An HTML page
containing evidence links is rejected before upload if their inventory or files
are missing. Keep `generation-audit.json` and the evidence directory beside the HTML for
publication. Download the whole report artifact to use its relative links
offline. Native records are also
retained in the report artifact. Evidence selection and redaction rules are defined in
[result contract](../reference/result-contract.md#evidence).
