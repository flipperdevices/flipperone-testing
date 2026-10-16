# fo-lab-sandbox
Integration sandbox for fo-lab, with fake places and real Flipper One DUTs.

## Native test reports

Tests use the official `allure-pytest==2.16.2` adapter and Allure Report 3.20.1.
`python3 -m reporting.run` executes ordinary pytest tests and generates a standalone
English report by default. CI collects native results with `--no-html`, then runs
the final reporting action with `if: always()` in the **same local `fone-lab` job**.
Reporting adds no separate hardware lease or GitHub-hosted job.

The nightly suite contains **93 actual pytest cases**: 63 device assertions across
three checkpoints, four kernel selftests, two network directions and 24 installation,
MCU, identity, workload and health checks. The twelve completion phases remain in
`summary.json`; they are not duplicated as extra passing Allure tests.
See [Allure usage and examples](nightly/ALLURE.md) and the
[result, history and publication contract](nightly/REPORTING.md).
The [Linux + MCU physical validation](nightly/reports/2026-10-16-mcu-nightly.md)
installed fresh coherent dev Linux and MCU in one local job. It produced
**89 passed, 1 failed and 3 skipped**: the new MCU power check detected a reported
battery level of **165%** after Linux workloads and reboot. All 82 existing Linux
cases and the MCU's 20 embedded checks passed. The
[Allure report](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/allure/nightly-linux/38887812564/1/index.html)
is verified in S3 and attached to the
[workflow](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38887812564).
Qualification remains red; the remaining MCU checks were skipped after failure.
Baseline restoration passed **19/19 checks**, including verified MCU/NVM/Linux
recovery and the original NVM readback digest.

The earlier Linux-only [single-job physical validation](nightly/reports/2026-10-15-single-job-nightly.md)
passed **82/82 native tests on the real FO**, using the latest successful dev
bundle selected at dispatch. Selection, selftest compilation, installation,
qualification and Allure publication all ran in **one local job**. Its
[Allure report](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/allure/nightly-linux/38805230985/1/index.html)
is verified in S3 and attached to
[workflow 38805230985](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38805230985).
The workflow completed in **12 min 2 s**; restoration passed **19/19 checks**,
with the complete dispatch-to-restored cycle taking **18 min 43 s**.
The report preserves the previous physical nightly in its history.

Local orchestration validation also passed 68 relevant unit tests and 32 subtests,
plus `actionlint` for all ten workflows. A simulated selftest-build failure
produced a single broken Allure case with the failed build and skipped
qualification outcomes. The [earlier two-job validation](nightly/reports/2026-10-15-nightly-workflow.md)
is retained as historical evidence.

[Native framework validation](nightly/reports/2026-10-15-native-allure.md) passed
on our local fake FO: 165 unit tests, 140 subtests and two console tests. The
[published report](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/allure/framework-check/38767271251/1/index.html)
shows 167 distinct cases and three launches of history. The real DUT was not used.

## Manual Linux nightly qualification

The current `peak-smoke` profile checks that the DUT survives brief peak loads,
with two minutes of CPU stress; it is not an endurance or full-memory qualification.
The earlier, pre-native [15 October qualification report](nightly/reports/2026-10-15-cpu120.md) records
[run 38746796447](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38746796447):
all **10 phases and 63 device checks passed**, and the workflow succeeded.
The [English HTML report](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/linux/38746796447/1/index.html)
was published to S3 and attached to the workflow results; its URL was submitted
to the workflow summary.
Dispatch to job completion took **11 min 9 s**. Baseline restoration
passed **19/19 checks**; fresh health at **14:12:33 UTC** put dispatch-to-restored
baseline time at **17 min 31 s**.

The earlier [60-second CPU report](nightly/reports/2026-10-15-peak-smoke.md)
preserves its passing DUT/restoration checks and the S3 failure before credentials
were configured. That 120-second CPU run recorded 17 new I²C recoveries and 25 battery
read/status error lines; these are documented diagnostics, not current failure gates.

The [earlier qualification report](nightly/reports/2026-10-15.md) preserves the
**20-minute CPU profile** and its original results. The dev build still has an
observed intermittent boot panic and diagnostic findings; passing selected checks
does not establish that it is defect-free. Scheduling remains disabled.

The [nightly workflow](.github/workflows/nightly-linux.yml) installs the latest
successful dev update bundle and runs Linux and MCU checks on one real DUT.
There is **no schedule**. One `linux-nightly` job uses our local `fone-lab` runner
and the `fo-test:nightly-builder-v1` image. It leases the real FO, selects one
successful dev bundle, builds its four kernel selftests, then downloads that exact
selection, installs it and runs the tests. The real FO remains allocated during
compilation. No fake place or intermediate tool archive is needed.

Allure generation and publication run as the final action in this same job with
`if: always()`, including when selection, compilation or qualification fails.

Dispatch through the existing Linux entry point:

```sh
gh workflow run test-linux.yml --ref codex/nightly-linux-suite -f suite=nightly
# Optional reproducible rerun of a recent successful bundle:
gh workflow run test-linux.yml --ref codex/nightly-linux-suite -f suite=nightly -f build_number=97
```

[resolve.py](nightly/resolve.py) checks the successful Buildbot bundle/rootfs/kernel
builds, dev branch pins, exact component revisions, archive size and SHA-256.
Bundles older than 48 hours are rejected. The resulting manifest installs Linux
with `data_policy: reset`; the stand's cached restoration baseline stays separate.
The matching successful dev MCU is also installed and verified. MCU identity, heap,
power, desktop, embedded unit tests and uptime continuity are checked before loads
and after Linux reboot; see [MCU coverage and installation](nightly/MCU.md).
The original MCU/NVM and Linux baseline is restored after the lease.

| Stage | Required result / budget |
| --- | --- |
| Install | Managed `fo prepare`, verified archive SHA; exact rootfs, kernel and Desktop profile |
| MCU | Verified f2 dev write; CLI identity/UID, heap, power, desktop, uptime continuity and the built-in `unit_tests` suite |
| Device smoke | 21 initialization checks, MCU CLI, SSH, working thermal sensors |
| CPU | 120 seconds of `stress-ng --cpu 0 --cpu-method all --verify`, using all CPU cores |
| Memory | 45 seconds of verified VM stress, two workers sharing 512 MiB, then one complete `memtester 16M 1` pass; shared 60-second budget |
| UFS | A private 128 MiB file, one complete fio CRC32C write/read verification cycle, ≤60 seconds; a faster successful cycle is not prolonged |
| Ethernet | iperf3 to the runner, 60 seconds each direction; positive traffic and a completed measurement interval required |
| Kernel | Four selftests from the running kernel commit: pidfd, membarrier single/multi, rseq |
| Health | No unexpected reboot or new critical kernel errors; repeat 21 device checks |
| Planned reboot | Same installed identity, new boot ID, clean critical-error scan, repeat device/USB checks |

The single job has a 100-minute limit. Selftest compilation has a 25-minute
deadline within a 26-minute step. After compilation, qualification has up to
45 minutes, including firmware download, and must finish within 80 minutes of
dispatch. Fewer than 30 minutes remaining fails before downloading and installing
firmware. Raw evidence upload has a 5-minute limit, the final Allure action has a
12-minute limit, and automatic restoration is expected within another 15 minutes.
These are execution budgets;
an unavailable runner or blocked queue cannot guarantee a wall-clock completion time.
Each DUT command also
has its own timeout and process-group cleanup. Temperatures/frequencies are sampled
every five seconds. The suite does not alter governors or reload drivers. Storage
must be verified as UFS; fio only touches its own temporary file. Wi-Fi association,
Bluetooth pairing, sound output, both physical Ethernet links and external displays
are outside this suite; their device initialization is checked.
Starting CPU stress requires 15 minutes left for all remaining mandatory stages.
Reruns use a new dispatch so
the original run's creation timestamp cannot accidentally extend the budget.
The memory pass must allocate the full 16 MiB and complete all 18 memtester checks;
timeout, a partial pass or a reduced test mask cannot pass. fio never uses
`time_based` to stop verification early: both the full write and full verified read
must complete. The VM allocation and small memtester pass do not cover all RAM.
Performance metrics, I2C recovery events, ordinary driver warnings and network
retransmits/drops remain diagnostics without arbitrary failure thresholds; explicit
critical kernel faults, data mismatches and incomplete mandatory tests fail.

Provision the runtime and builder images once on the Linux runner host. The
runtime image contains the pinned workload binaries/libraries; the builder image
adds the cross compiler. To bootstrap or deliberately update that runtime:

```sh
git -C ../flipper-linux-kernel archive --format=tar KERNEL_SHA > kernel.tar
# Transfer kernel.tar and nightly/ to the Linux Docker host, then:
sudo python3 nightly/build_tools.py --kernel-revision KERNEL_SHA \
  --kernel-archive kernel.tar --output tools
sudo docker build -f nightly/Dockerfile -t fo-test:nightly .
sudo docker build -f nightly/Dockerfile.builder \
  --build-arg BASE_IMAGE_ID="$(sudo docker image inspect fo-test:nightly --format '{{.Id}}')" \
  -t fo-test:nightly-builder-v1 .
```

Each workflow run fetches an immutable Git export of the selected kernel and
rebuilds the selftests automatically at the beginning of the job. No host Docker
access or package installation is needed inside the job. It verifies the pinned
runtime checksums, replaces the old selftests and records the selected kernel,
compiler/package versions and SHA-256 inventory in the resulting tool bundle.
Selection, building and qualification share the same workspace: firmware download
uses the saved selection without selecting dev again, and the tool/kernel identity
is checked before flashing. ARM64 tools carry their own loader/libraries; DUT libc
is untouched. See [tool preparation](nightly/TOOLS.md).

The `nightly-linux-RUN_ID` artifact is retained for 14 days and contains selection provenance, installation
reports, native pytest results, phase JUnit/JSON, three device inventories, iperf JSON, sanitized lab events
and `dut-evidence.tar.gz` with workload logs, selftest output, dmesg and telemetry.
`summary.json` names the `peak-smoke` profile and records workload parameters,
budgets and actual phase durations. `memory.log` contains memtester output;
`memory-stress.log` and `memory-stress.json` describe the separate VM load.
Passwords are redacted from reports and text logs. Raw UART streams (including
RX/TX and `serial.jsonl`) stay on the lab host because console login can put
credentials there. Nightly exports decoded transcripts only after redacting known
lease secrets and credential fields. Its Allure **Global Attachments** embeds all
collected text diagnostics, `run-evidence.zip` and an index with per-file SHA-256.
See the [MCU power failure investigation](nightly/investigations/2026-10-16-mcu-power.md)
for the confirmed cause of the observed `165%` and a proposed firmware patch.
A missing test, skipped mandatory
device check, all-skipped selftest or interrupted suite cannot pass.
Critical kernel signatures at the initial baseline or captured console fault events
also fail qualification, including faults during installation that a later boot
might otherwise hide.
Missing console session metadata or an event history that does not match the
leased DUT also fails qualification.

### Allure report, history and S3 publication

See [reporting format and publication contract](nightly/REPORTING.md).

The shared [reporting action](.github/actions/allure-report/action.yml) renders
native results after successful or failed execution. Its standalone
`report/index.html`, sanitized inputs, audit and publication outcome are saved in
`allure-<suite>-<run_id>-<attempt>` for 30 days. The report shows actual test status,
meaningful steps, selected evidence, metrics and temperature plots. A failed
prerequisite, interrupted execution or missing mandatory check cannot become a
successful qualification. Report generation and publication remain separate
outcomes from DUT testing and baseline restoration.

Run a local suite and generate its report, or regenerate from downloaded native
results (choose a fresh output directory):

```sh
python3 -m pip install -r requirements-test.txt
npm ci --prefix nightly/allure --ignore-scripts
python3 -m reporting.run --suite local-unit --results test-results/local-unit -- tests/unit -q
python3 -m reporting.finish --results downloaded-results --output rebuilt-report \
  --suite nightly-linux --source-status failure
```

Use the actual source status when regenerating. The wrapper writes
`<results>/allure-report/report/index.html`; it preserves pytest's failure exit
code even when rendering succeeds. Native history uses test identity plus stable
suite, checkpoint and workload profile. Build/run identifiers are provenance, not
comparison keys. CI restores bounded history from earlier artifacts for the same
repository, workflow, branch and suite; both failed and successful launches remain
eligible. History artifacts are retained for 90 days. Metric keys include the
profile, so different CPU/RAM/storage/network settings are not compared as one
performance baseline. There are no performance thresholds.

[publish_report.py](nightly/publish_report.py) publishes only that HTML to the
existing `bsb-qa-runners-crash-reports` bucket in `eu-central-1`, using the key
`runner-logs/fo-lab-sandbox/allure/<suite>/<run_id>/<run_attempt>/index.html`. It refuses to
overwrite different content and emits `report_url` only after an anonymous HTTPS
GET returns the exact uploaded bytes. Publication status is saved separately in
`publication.json` and the Actions job summary; the artifact remains the
downloadable copy when publication fails.

The required repository secrets are `QA_AWS_ACCESS_KEY_ID` and
`QA_AWS_SECRET_ACCESS_KEY`; they are exposed only to the publication step, not to
the DUT or qualification controller. **Historical publication was verified in
run 38746796447 using the previous HTML generator:** anonymous GET returned HTTP 200 and exactly the
HTML bytes from the [Actions artifact](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38746796447/artifacts/11979347657).
The artifact also preserves `report-publication-summary.md`, containing the exact
S3 link submitted to the workflow summary; GitHub reported no summary-upload
errors. This is historical evidence, not validation of the new native workflow.
The [archived Allure pilot](nightly/ALLURE.md#historical-pilot-evidence) and its
original report URLs are preserved. `report.py` and `allure_export.py` remain
archived-evidence tools; current tests produce native Allure records directly.
There is still no schedule.

**Job success is not restoration success.** After the job releases its lease,
fo-lab restores the configured MCU/NVM and Linux baseline asynchronously. An operator
must check `fo-lab status --json` or the runner's `/api/status`: no active lease/job,
fone01 free, a new successful provisioning report after this lease, and current
baseline health checks passing. The known USB-mux driver advisory is reported
separately. Archive that observation with the run; `summary.json` deliberately
retains `restoration: pending-external-observer`; the independent audit is separate.
Enable a schedule only
after the complete manual run **and** this restoration check succeed.

Save `/api/status` before leasing and after restoration, then verify the snapshots:

```sh
python3 nightly/check_restore.py --before status-before.json --after status-after.json \
  --not-before JOB_FINISHED_AT_ISO8601 --output restoration.json
```

The status API does not retain a completed lease ID in its provisioning report;
this gate records that its correlation uses the end-of-job timestamp. Keep the
Actions run link and the observed lease ID alongside the snapshots.

Local checks (no DUT): `python3 -m reporting.run --suite local-unit --results test-results/local-unit -- tests/unit -q` and
`actionlint .github/workflows/test-linux.yml .github/workflows/nightly-linux.yml`.

## Independent Linux and MCU tests

Two manually dispatched workflows request different configurations from
`fone-lab`. Each leases one real DUT, prepares its state and runs only its own
suite plus the common lease checks. Both save `ready.json`, native Allure results
and JUnit results, then use the shared final reporting action in the same job.

| Workflow file | Test file | State | Requested UARTs | Requested USB |
| --- | --- | --- | --- | --- |
| [test-linux.yml](.github/workflows/test-linux.yml) | [test_linux.py](tests/preparation/test_linux.py), [test_linux_devices.py](tests/preparation/test_linux_devices.py) | `linux` (SSH ready) | `cpu-console,mcu-cli,probe-cli` | `dut` |
| [test-mcu.yml](.github/workflows/test-mcu.yml) | [test_mcu.py](tests/preparation/test_mcu.py) | `mcu` or `mcu-standalone` | `cpu-console,mcu-cli,mcu-log,probe-cli` | `probe` |

Run them separately from GitHub Actions → **test-linux** / **test-mcu** →
**Run workflow**, or from a checkout containing these workflows on GitHub:

```sh
gh workflow run test-linux.yml
gh workflow run test-mcu.yml -f mcu_state=mcu
gh workflow run test-mcu.yml -f mcu_state=mcu-standalone
```

`mcu` leaves CPU power unchanged. `mcu-standalone` shuts Linux down and stops
the CPU app; the test verifies this through the MCU CLI. Linux tests check the
kernel and rootfs build over SSH; MCU tests check `device_info`. The common
tests verify the baseline, prepared state, updated lease, DUT count and exact
UART/USB selections. Missing required interfaces or failed checks fail the job.

Linux also reports a separate initialization result for each built-in device:
NAU8822 analog audio, HDMI and DisplayPort audio, MCU, both Ethernet ports,
Wi-Fi, Bluetooth, SPI display, GPU, five input devices, four RGB LEDs, RTC
and UFS storage (21 checks). Devices are matched by driver, device-tree
identity or stable names, without relying on card/event/interface numbers.
The analog audio check requires the NAU8822 codec driver, its ALSA card,
control node and both playback and capture PCM nodes; HDMI alone cannot pass it.
No attached monitor, Ethernet link or Wi-Fi association is required.

These tests verify registration and exposed device nodes, not audible sound,
radio connectivity or physical input/output. They do not reload drivers or
repair devices. `linux-devices.json`, `dmesg.txt` and `devices_deferred.txt`
are saved alongside JUnit in the `test-linux` artifact for failure triage.
Kernel messages are diagnostic evidence, not a blanket pass/fail criterion.
Run only the initialization checks inside a prepared Linux lease with
`python3 -m reporting.run --suite linux-devices --results test-results/devices -- tests/preparation/test_linux_devices.py -v --lg-env "$(fo labgrid-env)"`.

Edit `container.env` in each workflow to change its resource request. Managed
preparation requires `cpu-console,mcu-cli,probe-cli` in **both** workflows.
`FO_STATE` is passed explicitly to `fo state`; the environment variable alone
does not prepare a DUT. An empty or omitted `FO_UARTS` / `FO_USB` means all
available resources. USB selections are explicit so the Linux job receives
the DUT port and the MCU job receives the probe port. State-only preparation
does not need to flash either component.

Inside an already leased job container, the test files can also be run separately:

```sh
export FO_SUITE=linux FO_STATE=linux
fo state dut0 "$FO_STATE" --report ready.json
python3 -m reporting.run --suite linux-smoke --results test-results/linux -- tests/preparation/test_contract.py tests/preparation/test_linux.py tests/preparation/test_linux_devices.py -v --lg-env "$(fo labgrid-env)"

export FO_SUITE=mcu FO_STATE=mcu
fo state dut0 "$FO_STATE" --report ready.json
python3 -m reporting.run --suite mcu --results test-results/mcu -- tests/preparation/test_contract.py tests/preparation/test_mcu.py -v --lg-env "$(fo labgrid-env)"
```

One physical DUT serves these workflows in turn. After each lease the stand
restores its baseline; fone01 currently reinstalls firmware and resets data
even after state-only tests. Different firmware versions are requested through
`fo prepare` and a pinned manifest (see `managed-firmware.yml`).

## Combined acceptance workflows

`managed-state` is a manually dispatched acceptance workflow on `fone-lab`.
Its MCU and Linux jobs lease the real DUT in turn, call `fo state`, verify the
runtime identity and run a strict CLI/SSH check. `ready.json` is saved for each
suite. The current stand baseline is MCU `93d73772` and Linux rootfs `1178`/Desktop.
Its MCU job requests `mcu-standalone`, then returns to Linux in the same lease
to verify the transition. The independent workflows above each run one suite.

For jobs that install other versions, first `fo upload` the pinned artifacts,
then `fo prepare dut0 --manifest versions.json --state mcu|linux`.
This additionally needs a qualified programmer and cached restoration baseline
in the lab host configuration. The state acceptance workflow does not flash.

Workflows use `actions/checkout@v7` and `actions/upload-artifact@v7`, whose
runtime is Node.js 24. The stand runner `2.337.0` already includes Node 24.
The UART permission check opens the path advertised in the lease manifest;
with capture enabled this is a `logged-*` PTY. The physical UART is owned
by the capture broker. Non-leased raw and logged MCU CLI paths must remain
inaccessible to a CPU-console-only job.
