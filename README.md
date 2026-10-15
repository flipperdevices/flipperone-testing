# fo-lab-sandbox
Integration sandbox for fo-lab, with fake places and real Flipper One DUTs.

## Manual Linux nightly qualification

The [15 October manual qualification report](nightly/reports/2026-10-15.md)
records one complete passing run and verified baseline restoration, plus an
intermittent dev boot panic and diagnostic findings. Scheduling remains disabled.

The [nightly workflow](.github/workflows/nightly-linux.yml) installs the latest
successful dev update bundle and runs an extended Linux suite on one real DUT.
There is **no schedule**. Dispatch through the existing Linux entry point:

```sh
gh workflow run test-linux.yml --ref codex/nightly-linux-suite -f suite=nightly
# Optional reproducible rerun of a recent successful bundle:
gh workflow run test-linux.yml --ref codex/nightly-linux-suite -f suite=nightly -f build_number=97
```

[resolve.py](nightly/resolve.py) checks the successful Buildbot bundle/rootfs/kernel
builds, dev branch pins, exact component revisions, archive size and SHA-256.
Bundles older than 48 hours are rejected. The resulting manifest installs Linux
with `data_policy: reset`; the stand's cached restoration baseline stays separate.
MCU firmware is checked against the original baseline, not upgraded by this suite.

| Stage | Required result / budget |
| --- | --- |
| Install | Managed `fo prepare`, verified archive SHA; exact rootfs, kernel and Desktop profile |
| Device smoke | 21 initialization checks, MCU CLI, SSH, working thermal sensors |
| CPU | 20 minutes of `stress-ng`, verification enabled |
| Memory | `memtester`, 256 MiB × one complete pass, ≤10 minutes |
| UFS | A private 1 GiB file, fio CRC32C write/read verification, ≤10 minutes |
| Ethernet | iperf3 to the runner, 120 seconds each direction; positive traffic required |
| Kernel | Four selftests from the running kernel commit: pidfd, membarrier single/multi, rseq |
| Health | No unexpected reboot or new critical kernel errors; repeat 21 device checks |
| Planned reboot | Same installed identity, new boot ID, clean critical-error scan, repeat device/USB checks |

The controller has a 100-minute budget from dispatch, including queue and download, with a 105-minute job
limit and a 15-minute allowance for automatic restoration. Each DUT command also
has its own timeout and process-group cleanup. Temperatures/frequencies are sampled
every five seconds. The suite does not alter governors or reload drivers. Storage
must be verified as UFS; fio only touches its own temporary file. Wi-Fi association,
Bluetooth pairing, sound output, both physical Ethernet links and external displays
are outside this suite; their device initialization is checked.
Queue/setup over 20 minutes fails before selection; starting CPU stress requires
75 minutes left for all remaining mandatory stages. Reruns use a new dispatch so
the original run's creation timestamp cannot accidentally extend the budget.

Before a kernel revision is first tested, build its matching tools **outside a DUT
lease**, on the Linux runner host. Use an immutable source export so case-folding
filesystems cannot corrupt the kernel source:

```sh
git -C ../flipper-linux-kernel archive --format=tar KERNEL_SHA > kernel.tar
# Transfer kernel.tar and nightly/ to the Linux Docker host, then:
sudo python3 nightly/build_tools.py --kernel-revision KERNEL_SHA \
  --kernel-archive kernel.tar --output tools
sudo docker build -f nightly/Dockerfile -t fo-test:nightly .
```

The builder records its image digest, Debian snapshot, packages, hashes and exact
kernel commit. ARM64 tools carry their own loader/libraries; DUT libc is untouched.
A mismatched tool/kernel revision fails before flashing. Currently `fo-test:nightly`
is provisioned locally on `fone-test-runner`; refreshing it for a new kernel remains
an explicit operator step before enabling a recurring run.

The `nightly-linux-RUN_ID` artifact contains selection provenance, installation
reports, per-phase JUnit/JSON, three device inventories, iperf JSON, sanitized lab events
and `dut-evidence.tar.gz` with workload logs, selftest output, dmesg and telemetry.
Passwords are redacted from reports and text logs. Raw UART streams (including
RX/TX and `serial.jsonl`) stay on the lab host because console login can put
credentials there; only parsed, sanitized session metadata/events are exported.
A missing test, skipped mandatory
device check, all-skipped selftest or interrupted suite cannot pass.
Critical kernel signatures at the initial baseline or captured console fault events
also fail qualification, including faults during installation that a later boot
might otherwise hide.
Missing console session metadata or an event history that does not match the
leased DUT also fails qualification.

**Job success is not restoration success.** After the job releases its lease,
fo-lab restores the configured MCU/NVM and Linux baseline asynchronously. An operator
must check `fo-lab status --json` or the runner's `/api/status`: no active lease/job,
fone01 free, a new successful provisioning report after this lease, and current
baseline health checks passing. The known USB-mux driver advisory is reported
separately. Archive that observation with the run; `summary.json` deliberately
leaves `restoration: pending-external-observer` until then. Enable a schedule only
after the complete manual run **and** this restoration check succeed.

Save `/api/status` before leasing and after restoration, then verify the snapshots:

```sh
python3 nightly/check_restore.py --before status-before.json --after status-after.json \
  --not-before JOB_FINISHED_AT_ISO8601 --output restoration.json
```

The status API does not retain a completed lease ID in its provisioning report;
this gate records that its correlation uses the end-of-job timestamp. Keep the
Actions run link and the observed lease ID alongside the snapshots.

Local checks (no DUT): `python3 -m pytest -q tests/unit` and
`actionlint .github/workflows/test-linux.yml .github/workflows/nightly-linux.yml`.

## Independent Linux and MCU tests

Two manually dispatched workflows request different configurations from
`fone-lab`. Each leases one real DUT, prepares its state and runs only its own
suite plus the common lease checks. Both save `ready.json` and JUnit results.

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
`pytest tests/preparation/test_linux_devices.py -v --lg-env "$(fo labgrid-env)"`.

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
pytest tests/preparation/test_contract.py tests/preparation/test_linux.py tests/preparation/test_linux_devices.py -v -s --lg-env "$(fo labgrid-env)"

export FO_SUITE=mcu FO_STATE=mcu
fo state dut0 "$FO_STATE" --report ready.json
pytest tests/preparation/test_contract.py tests/preparation/test_mcu.py -v -s --lg-env "$(fo labgrid-env)"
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
