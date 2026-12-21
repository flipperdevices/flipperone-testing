# Writing a Release Test Report

Use the [template](report-template.md) to summarize tested scenarios,
verified fixes, known issues, and testing limitations.

## Files and naming

Copy [report-template.md](report-template.md) to
`docs/release/reports/<release>/report.md`, where `<release>` is the base
release version, for example `0.2.0`. Keep supporting files in that directory
and add the report to the [reports index](reports/README.md).

Use `Flipper One FlipperOS <version> — Test Report` as the title.
The candidate suffix belongs to the version: `0.2.0-RC` for a report spanning
the RC series, or the exact version, such as `0.2.0-rc3`, for one candidate.
Use the same version label in the index. Record the latest tested build in
the metadata and list all tested builds in Appendix A.

Write reports in English. Replace template placeholders with recorded facts.
Use `—` for unavailable component versions or revisions, as in the example.
Explain gaps in results or conclusions in the text.

## Report status

Use the workflow **Draft → Final**:

| Status | Meaning |
| --- | --- |
| Draft | The report is being prepared or substantially revised. |
| Final | The report has been reviewed and accepted for the stated builds and scope. |

Review takes place in the report's pull request. Include `Final` in the same
PR that delivers the reviewed report. Update the status in the report and
the reports index together with the content.

For substantial changes to a Final report, return it to Draft while revising
it, then set Final again when the update is reviewed and accepted. Substantial
changes include new tested builds or results and changes to scope, risks,
or conclusions. Keep these status changes in the PR with the updated content.
Spelling and formatting corrections that preserve the findings keep Final.

## Main report

Keep the four main sections readable without opening the appendices.
Use user scenarios and observable behavior; put detailed versions,
statistics, and issue lists in the appendices.

Keep the four metadata fields from the template: Report date, Device,
Latest build tested, and Report status.

| Section | What to include |
| --- | --- |
| 1. Summary | Main verified capabilities, verified fixes, unresolved risks, and deferred work. Include only metrics supported by Appendix B or the verified-fix list. |
| 2. Test Results | One row per product area: status and a short description of the scenarios tested and observed results. |
| 3. Main Risks for Users | Scenarios, user-visible impact, and confirmed workarounds for the most significant limitations. Link the full issue list in Appendix E. |
| 4. Test Limitations | Deferred or incomplete checks, coverage gaps, and the builds and hardware to which conclusions apply. State the reason and user impact where known. |

Use **🟢 Passed** only for the described scenarios, **🟡 Known issues** for
observed limitations, and **⚪ Partially tested** for incomplete scope.
If an area has no executed checks, state that explicitly in Test Limitations.

In Test Limitations, rename the area-specific subsection (Power and Battery
in the example) to match the deferred work. Keep Coverage and Scope of the
Findings. Describe known gaps and explicitly state any uncertainty about
their impact; do not infer missing results or workarounds.

## Appendices and evidence

Use collapsible appendices in the template's order:

- **A. Test Environment and Component Versions** — Device, Builds tested,
  Methods, and Test run. Link the tested bundles and TestOps launch. The
  component table describes the latest tested build: FlipperOS, MCU firmware,
  Linux kernel with its variant, Linux root filesystem, FlipCTL, Boot menu,
  Installer, and Recovery. Link the build manifest.
- **B. Test Statistics** — reconciled counts and their scope, using the rules below.
- **C. Release Changes and Verified Fixes** — checked changes and fix retests,
  with evidence and versions for each fix. Identify separate component builds;
  a successful retest on them does not establish a fix in the release bundle.
- **D. Core Functionality Tested** — product areas and executed scenarios.
- **E. Known Issues and Limitations** — all known candidate limitations,
  grouped by area, in two-column tables: Limitation (or Known issue) and Issue.
  Add affected builds in the description where recorded. Keep the groups
  relevant to the report; add, rename, or remove groups as needed.

Put evidence links next to the claims they support. An issue being closed
does not verify a fix. An issue observed on an earlier candidate remains
identified with that build until retested. Put confirmed workarounds for
the main user risks in section 3; use `None documented` or
`No general workaround confirmed` when appropriate.

## Counting results

Use these rows in Appendix B: Passed, Failed, Execution error, Skipped,
No final result, and Total. Keep the TestOps status labels from the template;
No final result has `—` in that column. The outcome counts must add up to Total.

Count test variants from the source results. In the summary, use
`Test variants across tested builds` (or `Test variants` for one build),
`Passed`, `Fixes verified`, and `Test variants with no final result`.
Explain which builds the totals cover and whether they include failures
recorded before fixes or retests, as in the 0.2.0-RC report.

Keep No final result separate from Skipped. It describes variants without
a final result in the source data; do not assume why a result is missing.
Report any known gaps in section 4 and state when their impact is unknown.

Failed variants and unique defects are different counts. Count verified fixes
from the retest list in Appendix C, rather than from failed variants.
An execution error may originate in the test itself. Combined results from
earlier builds do not establish the outcome on the latest build.

## Before review

- Check that the title and index use the same version label and that the
  metadata and component table identify the latest tested build.
- Reconcile the summary metrics with Appendix B and the verified-fix list.
- Check that each Passed claim has a tested scope and that incomplete
  testing and unknowns are visible in section 4.
- Verify issue, retest, bundle, manifest, and TestOps links.
