# Complete native nightly validation — 15 October 2026

The [manual workflow](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38775772762)
passed **82/82 atomic pytest tests on the physical FO**, published
[Allure to S3](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/allure/nightly-linux/38775772762/1/index.html),
and returned the stand to its original baseline. Restoration passed **19/19 checks**.
Scheduling remains disabled; all work ran on local `fone-lab` runners.

## Execution and selected dev build

The physical run used commit `328513b3a13165603a358df1b29c64848c0de6a3`.
Dispatch at **17:15:12 UTC** supplied no build override. Preparation selected the
latest successful coherent dev bundle **97**, rootfs **1228**, Desktop profile,
kernel **7.3.0-rc7-gd66a9f4f3efa** at 17:15:19 UTC. The exact kernel revision was
`d66a9f4f3efa5f14df5db733ef77f8abe68c371a`.

The preparation job ran on `fo-slot-2-1e0f1dde`, using a fake place without USB
and the provisioned `fo-test:nightly-builder-v1` image. It rebuilt the four selftests
from the selected kernel and sealed the selection, tool checksums and compiler
provenance in the [preparation artifact](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38775772762/artifacts/11994670237).
This took about four minutes. A fake place is required because the current lab
allocates at least one place per job; compilation does not need a physical FO.

The main job ran on `fo-slot-1-42c19d87`, using `fo-test:nightly`, physical place
`fone01` and observed lease `3ede264f3dc7`. It consumed that exact preparation
artifact and downloaded the already selected firmware without selecting dev again.
Qualification ran from **17:33:41 to 17:43:42 UTC**. Allure was the final explicit
action in this same job, from **17:43:45 to 17:44:02 UTC**. The main job completed
successfully at **17:44:10 UTC**, 28 min 58 s after dispatch.

All **10 controller phases** and all **82 native tests** passed. Native result UUIDs
matched the mandatory inventory exactly, with 82 distinct history identities,
zero skipped cases and pytest exit code 0. The cases cover 63 device checks at
three checkpoints, four kernel selftests, two network directions and 13
installation, identity, workload and health checks.

| Check | Observed result |
| --- | --- |
| CPU | Verified all-core stress for 120 s; peak sampled temperature 85.922 °C |
| RAM | Verified VM stress and complete memtester pass within the 60 s budget |
| UFS | One complete 128 MiB private-file CRC32C write/read cycle, about 2.8 s |
| Ethernet | 60 s per direction; about 941.4 Mbit/s in each direction |
| Kernel | pidfd, membarrier single/multi and rseq selftests passed |
| Reboot | Planned reboot returned the selected build and working DUT USB |

Performance values are observations, not regression thresholds. Diagnostics recorded
6 I²C recoveries, 92 RX drops and 2,256/6 forward/reverse TCP retransmits; battery
error count was zero. No mandatory critical-kernel or identity check failed.
The short profile is not endurance testing or full-RAM coverage.

## Report and workflow evidence

The [Allure artifact](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38775772762/artifacts/11994589610)
contains native results, HTML, generation/publication audits and the exact workflow
summary Markdown. The [raw qualification artifact](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38775772762/artifacts/11994314876)
contains the selection, controller results, sanitized diagnostic logs and device evidence.

Anonymous HTTPS retrieval returned **200**, `text/html; charset=utf-8`, with inline
content disposition. The S3 object and artifact were byte-for-byte identical:
**4,961,917 bytes**, SHA-256:

```text
537e4713f975dd9bbd6b03423a424981b8f11a47250cb7052606154d0d0c34a2
```

Browser inspection showed **82 passed**, zero global errors and no retries. The
CPU case displayed 2 min 0 s and its attachment showed `--timeout 120s`, return
code 0 and thermal samples. The report includes 12 numeric metrics. This is the
first physical native nightly history entry; the separate framework suite's
three-launch history is documented in the [earlier validation](2026-10-15-native-allure.md).

The archived workflow-summary Markdown contains the exact public URL. Publication
and final reporting steps succeeded; GitHub reported zero job annotations.
The private GitHub summary UI was not visually inspected. HTML/report artifacts
expire after 30 days, raw qualification evidence after 14 days, and history after
90 days. The committed evidence below preserves the validation summary.

## Baseline restoration

Automatic provisioning completed at **17:50:11 UTC**. A fresh health check passed
at **17:51:07 UTC**, after provisioning and after the main-job completion boundary.
All seven provisioning steps and all seven health checks passed. The
[`check_restore.py`](../check_restore.py) audit passed all 19 conditions.

The restored identity matches the pre-run baseline: rootfs **1178**, kernel
**7.3.0-rc2-g28eede17bed1**, Desktop profile, MCU commit **93d73772**, clean, target 2.
All three places were free; jobs, leases and queue were empty. The existing
HD3SS3220 USB-mux advisory remained, with a changed console line prefix after reboot.

Dispatch to verified restored health took **35 min 55 s**; job completion to
verified restored health took **6 min 57 s**. Service provision reports omit the
completed lease ID, so restoration is correlated by timestamps and exact baseline
identity, not by a lease identifier embedded in the provision report. Restoration
occurs after the job releases its lease and is verified separately from Allure.

## Final compact transfer validation

The physical run above transferred the full **187,284,068-byte** tool archive.
Its download took nearly 13 minutes. Subsequent commit **`bbd7550`** changes only
the preparation-to-main transfer: it sends the rebuilt selftests and provenance,
then reconstructs the full bundle from the main image's verified pinned runtime.
The workflow limits this download to ten minutes.

That later transfer change was **not rerun as a complete physical nightly**.
It was verified against this run's actual tool bundle inside the actual
`fo-test:nightly` image, as UID 1000, without network or DUT access. The compact
archive was **1,281,501 bytes**, about **146× smaller**. All **444 file hashes and
executable modes** matched after reconstruction, including the complete manifest
and checksum inventory. Runtime mismatch, tampering and incomplete reconstruction
fail before firmware installation.

The final code passed **198 unit tests and 161 subtests**; all ten workflows passed
`actionlint`. A deliberate preparation-failure fixture generated a broken Allure
case with upstream step outcomes and workflow timing. It was rendered locally,
without publishing synthetic failure evidence to S3.

[Machine-readable evidence](2026-10-15-nightly-workflow.json) ·
[Workflow](../../.github/workflows/nightly-linux.yml) ·
[Tool preparation](../TOOLS.md) · [Allure framework guide](../ALLURE.md)
