# Linux and MCU nightly validation — 16 October 2026

MCU installation and atomic checks are integrated into the existing single local
nightly job. The [physical run 38887812564](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38887812564)
at commit `bbbcb6001003858b5f60bf710550de940b5d7859` completed with **89 passed,
1 failed and 3 skipped**. The new MCU power check correctly rejected a battery
percentage of **165%** after the Linux workloads and planned reboot. This is a
failed firmware qualification, not a green acceptance run. Scheduling remains off.

## Firmware and execution

Exactly one job executed, on local `fone-lab` runner `fo-slot-1-94a3eb31`, using
`fo-test:nightly-builder-v1`, physical place `fone01` and lease `6bfd1e35e354`.
Selection, matching kernel-selftest compilation, downloads, both installations,
qualification and final Allure publication ran in that job. No GitHub-hosted job
or separate fake-place preparation job executed.

No build override was supplied. The latest successful coherent dev bundle **98**
was selected once at **10:31:48 UTC**: rootfs **1237**, Desktop profile, kernel
**7.3.0-rc7-gd66a9f4f3efa**, revision
`d66a9f4f3efa5f14df5db733ef77f8abe68c371a`. Its pinned MCU revision was
`93d73772144451b582d0ebbd5af61db41e40145e`, successful component builder **12**,
build **240**, f2 target. This revision was also the MCU dev HEAD when checked;
the MCU component can remain unchanged across fresh Linux bundles.

Both manifests agreed on the source MCU UF2 digest. The matching official dev
partition table matched its qualified digest. The 942,080-byte SWD image had
SHA-256 `16b55f7465a8035ccc256c213a86d500b7702d2db99ec5b8f4fe3a9b78cea4fd`;
offline conversion was byte-identical to the qualified fo-lab implementation.
Both MCU and Linux writes passed managed readback verification. The MCU runtime
identified itself as clean target 2, commit `93d7377`, with the original UID.

Dispatch was **10:31:39 UTC**; the job completed at **10:47:56 UTC**, taking
**16 min 17 s**. All 82 pre-existing Linux cases passed, including CPU stress for
120 seconds, RAM integrity within 60 seconds, full private-file UFS verification,
60 seconds of Ethernet traffic per direction, four kernel selftests, all three
device checkpoints and the planned Linux reboot. Peak sampled CPU temperature
was **84.999 °C**; Ethernet measured approximately **941.4 Mbit/s** each way.

## MCU coverage and failure

Before Linux workloads, MCU firmware/UID, heap, power, active CPU application,
initial uptime and the embedded `unit_tests` command passed. The command reported
**20 executed checks in 61 ms**, covering MinUnit, circular buffer, NVM and Clay.
It is one atomic aggregate firmware invocation in Allure, with its case list
attached. It does not contribute 20 invented pytest results.

After the planned Linux reboot, the heap check passed. The next `power info`
response contained:

| Property | Before workloads | After Linux reboot |
| --- | --- | --- |
| `BAT.level` | `96%` | `165%` |
| `charger.enabled` | `1` | `165` |
| `BAT.voltage` | `8594 mV` | `8573 mV` |
| `state` | `charged` | `charged` |

`TestMcuAfterReboot::test_mcu_runtime[power]` failed with
`Invalid battery percentage`. The remaining desktop, exact MCU identity and
uptime-continuity checks were skipped by the qualification guard. They are
explicitly unverified, and the mandatory-coverage gate also failed. Eleven of
twelve required controller phases passed; `mcu-after-reboot` failed.

The values are present in the captured device response, so this is not a parsing
or report-count issue. The root cause is unconfirmed. One source-level lead is
the selected firmware's [power CLI](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/93d73772144451b582d0ebbd5af61db41e40145e/applications/services/power/power_cli.c#L127):
it fills an uninitialized `PowerInfo` structure and ignores power-read return
values. That could expose invalid fields after failed reads; this run alone
does not establish causation or attribute the problem to the embedded tests.
No firmware fix or relaxed assertion is included in this change.

Diagnostics also recorded 21 I²C recoveries, 132 RX drops, 1,561/0 forward/reverse
TCP retransmits and zero Linux battery-error lines. These diagnostic counters
have no regression threshold. The MCU's invalid percentage is a separate
mandatory failure.

## Allure and publication

The [published Allure report](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/allure/nightly-linux/38887812564/1/index.html)
preserves all **93 distinct native cases** with matching UUID inventory and the
same 89/1/3 outcomes. It has zero infrastructure findings and zero browser-visible
global errors. The final reporting action succeeded despite qualification failure.
The raw evidence, standalone report and sealed history are attached to the
[workflow](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38887812564).

Anonymous HTTPS retrieval returned **200**. All **6,276,156 bytes** matched the
report artifact and generation/publication manifests. SHA-256:

```text
18dd089a91f31a84308ab62addd5f2f11a2b22b12c187c71092ffd28f1ea3e52
```

The exact S3 URL appears once in the saved submitted workflow-summary Markdown.
The private GitHub summary UI was unavailable without a browser login, so the
summary file and successful reporting step were verified instead. Two generic
runner annotations record the failing test command's exit code 1; publication
itself succeeded. Browser inspection confirmed the failed power case, its
response attachment and a previous-launch link. Sealed history has five launches;
the report includes twelve numeric metrics.

## Integration validation

The local unit suite passed **230 tests and 162 subtests**. All ten workflows
passed `actionlint`. Tests cover MCU selection coherence, qualified conversion,
hashes and malformed images, exact runtime SHA extraction, partial CLI output,
invalid sensor values, resets, firmware failures and stable Allure history IDs.

Two earlier physical attempts are retained as troubleshooting evidence:

- [38883851225](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38883851225)
  stopped after verified writes because Buildbot embeds a seven-character runtime
  SHA while the official release uses eight. Runtime identity now comes from the
  verified UF2 and is checked against the complete source revision.
- [38885891034](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38885891034)
  stopped at Linux RGB inventory. The sysfs attributes require privileged read
  access on this rootfs. Inventory now reads them with `sudo -n`, records file
  permissions/read errors and retains the original three-color assertion.

Both earlier attempts restored the baseline successfully, including matching NVM
readback digests. The current outcome above supersedes them.

## Baseline restoration

Automatic provisioning completed at **10:54:00 UTC**. Fresh health passed at
**10:54:38 UTC**, after the job's 10:47:56 UTC completion boundary. All **19/19**
restoration conditions passed: the seven provisioning steps, seven health checks,
identical baseline identities, all places free and no jobs, leases or queued work.
Baseline Linux is rootfs **1178**, kernel **7.3.0-rc2-g28eede17bed1**, Desktop;
MCU is clean target 2, official commit **93d73772**.

The managed recovery report confirms verified MCU and Linux writes and NVM
readback matching the original snapshot. NVM SHA-256:

```text
989d50f1399d9c1887aa3eeb01be87e982b7320fd85d9368d1fd94aad4bb7da4
```

Job completion to restored health took **6 min 42 s**; the complete
dispatch-to-restored cycle took **22 min 59 s**. Restoration is observed after
the lease ends, separately from the Allure qualification results. Service reports
do not embed the completed lease ID; the audit establishes temporal ordering and
matching identities. The existing USB-mux advisory remains outside mandatory gates.

[MCU coverage](../MCU.md) · [Machine-readable evidence](2026-10-16-mcu-nightly.json)
