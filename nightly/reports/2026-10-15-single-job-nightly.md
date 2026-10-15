# Single-job nightly validation — 15 October 2026

The [manual run 38805230985](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38805230985)
passed **82/82 atomic tests and 10/10 controller phases** at commit
`65b9d42fe4dd10eaf44891b041ffe0683980fd16`. Exactly one job executed, on local
`fone-lab` runner `fo-slot-1-30b9bc21`, using `fo-test:nightly-builder-v1` and
physical place `fone01`. The observed lease was `1d992a34bbae`. Other entry-point
suites were skipped. Scheduling remains disabled.

## Selection and execution

No build override was supplied. At **20:51:00 UTC**, the resolver selected the
latest successful coherent dev bundle **97**, rootfs **1228**, Desktop profile,
kernel **7.3.0-rc7-gd66a9f4f3efa**, revision
`d66a9f4f3efa5f14df5db733ef77f8abe68c371a`. This was still the latest successful
bundle; the suite did not pin the earlier run's build number. The selected archive
was downloaded and its size and SHA-256 verified before installation.

Selection, selftest compilation, firmware download, qualification and publication
all ran inside the same job and real lease, without a fake preparation job or
intermediate tool artifact.

| Stage | UTC timing / result |
| --- | --- |
| Dispatch | 20:50:49 |
| Build matching selftests | 20:51:01–20:51:53, passed |
| Download and verify selected firmware | 20:51:54–20:52:34, passed |
| Install and qualify | 20:52:34–21:02:29, passed |
| Final Allure action | 21:02:31–21:02:46, passed |
| Job completed | 21:02:51, success |

Dispatch to completed job took **12 min 2 s**. Native pytest returned exit code 0,
with 82 distinct history IDs and a complete matching UUID inventory. All mandatory
cases passed; there were no skipped cases or infrastructure findings.

CPU verification ran for 120 seconds and reached a sampled peak of **84.999 °C**.
The complete RAM checks stayed within their 60-second budget. UFS completed the
full 128 MiB private-file CRC32C write/read cycle. Ethernet ran for 60 seconds per
direction and measured about **941.4 Mbit/s** each way. All four kernel selftests,
post-load health checks, planned reboot, candidate identity and USB return passed.

Diagnostics recorded 3 I²C recoveries, 89 RX drops, 2,611/0 forward/reverse TCP
retransmits and zero battery error lines. These are observations without regression
thresholds; the short profile does not establish endurance or full-memory coverage.

## Allure, S3 and workflow links

The [published Allure report](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/allure/nightly-linux/38805230985/1/index.html)
is attached in the [report artifact](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38805230985/artifacts/12006787347).
The [raw test evidence](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38805230985/artifacts/12006443077)
and [history artifact](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38805230985/artifacts/12006722663)
are attached to the same workflow.

Anonymous HTTPS retrieval returned **200**, `text/html; charset=utf-8`, with inline
content disposition. All **5,183,940 bytes** matched the report artifact, generation
and publication manifests. SHA-256:

```text
c7c89ffbf1cfe50f192489d0c4eb6e90c67d8d3eb3a927d45d137d749c8d08eb
```

The exact S3 URL appears once in the saved submitted workflow-summary Markdown.
The final reporting action succeeded and the job has no check annotations. The
private GitHub summary UI was not visually inspected: the in-app browser had no
GitHub session and displayed the private repository's signed-out 404 page.

Browser inspection of S3 showed **82 passed**, zero global errors and no retries.
The CPU case's History tab links to the previous physical nightly
[38775772762](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38775772762).
The sealed history contains two launches, and the report contains 12 numeric metrics.
S3/report artifacts expire after 30 days, raw evidence after 14 days and history
after 90 days.

## Baseline restoration

Automatic baseline provisioning completed at **21:08:52 UTC** and fresh health
passed at **21:09:32 UTC**, after the main job's completion at 21:02:51 UTC.
All seven provisioning steps, all seven health checks and all **19 restoration
audit conditions** passed. All three places were free; jobs, leases and queue
were empty.

The baseline matched the pre-run snapshot exactly: rootfs **1178**, kernel
**7.3.0-rc2-g28eede17bed1**, Desktop profile, MCU commit **93d73772**, clean,
target 2. The existing HD3SS3220 USB-mux advisory remains outside the mandatory
restoration gates.

Job completion to verified restored health took **6 min 41 s**. The complete
dispatch-to-restored cycle took **18 min 43 s**. The audit used
[`check_restore.py`](../check_restore.py) with the main-job completion timestamp
as its lower boundary. Service provision reports omit the completed lease ID;
the evidence establishes temporal ordering and identical baseline identity, not
lease attribution embedded in the provision report. Restoration is checked after
the job releases its lease, separately from the Allure report.

[Machine-readable evidence](2026-10-15-single-job-nightly.json) ·
[Workflow](../../.github/workflows/nightly-linux.yml) · [Framework guide](../ALLURE.md)
