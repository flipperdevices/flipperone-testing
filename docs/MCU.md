# MCU firmware and runtime checks

Qualification installs Linux and MCU from one successful dev update bundle. Its
manifest pins both revisions. The MCU component build must have succeeded, and
the f2 UF2 checksum must match both manifests. A bundle may contain the same MCU
revision as an earlier Linux bundle.

## Image conversion

fo-lab owns the
[A/B converter](https://github.com/flipperdevices/flipperone-github-runner/blob/dev/fo_lab/programmers/mcu_ab.py).
The runner invokes its standalone offline archive. `mcu-image --describe`
supplies the supported partition-table SHA-256 and layout. Candidate selection
records the policy and archive hash; conversion requires that same archive.

The runner downloads the official dev partition table pinned by the converter's
SHA-256. Its publishing commit can differ from the firmware commit because the
artifacts are published independently. Unknown tables and malformed UF2s fail
before upload or flashing. Saved selections require converter provenance.

The converter places firmware in slot A, invalidates slot B and preserves the
Data/NVM boundary at `0x10f02000`. The runner verifies the conversion receipt
against the input hashes, output bytes/hash and selected policy before atomically
publishing `mcu-swd.uf2`. Conversion runs without hardware access.

The runtime commit string is read from the verified UF2 and checked against the
full source revision. This accommodates the builders' SHA abbreviation lengths
while retaining an exact expected runtime identity.

## Installation and restoration

The job leases the probe and DUT USB connectors and uses `fo upload` / `fo prepare`
for both components. fo-lab verifies cached fallback images, performs SWD readback
verification and checks runtime identities. Its cleanup restores the original
MCU, NVM snapshot and Linux after lease release. Tests retain the pre-install MCU
baseline as the hardware-UID reference.

## Runtime checks

After installation, qualification explicitly enters `mcu-standalone`, stopping
Linux and the CPU app. It repeats the eight MCU smoke checks at checkpoint
`mcu-standalone`: firmware/hardware identity, heap, power readings and limits,
desktop, thread stacks, CPU control apps, embedded unit tests and uptime
continuity within this standalone interval, then requests a haptic effect. The desktop must report
`no app is running`. With Linux stopped the MCU alone drives the shared power
bus, so this phase also scans its `main` I2C bus for the expander, FUSB302,
HD3SS3220, fuel gauge and charger. Linux-running groups do not scan that bus.

A separate mandatory transition returns to `linux`, validates readiness and
refreshes SSH connection data before the runtime groups below. It still runs
after standalone test failures; an unsuccessful Linux return blocks dependent
checks. The pre-workload uptime baseline is recorded afresh after this transition.

| Check | Before Linux workloads | After planned Linux reboot |
| --- | --- | --- |
| MCU write/readback | Desired SHA-256 and selected runtime identity | — |
| Firmware and hardware UID | Selected commit, clean build, target 2, original UID | Same identity and UID |
| Heap | Nonzero accounting, valid minimum and largest block | Same accounting checks |
| Power | One `power info` response: state, battery percentage/voltage, finite temperature/USB readings; battery 6000–8800 mV and 0–60 C, charger 0–85 C | Same checks |
| Thread stacks | `top 0` lists every thread with at least 64 free stack bytes | Same |
| Applications | `desktop list_apps` registers `cpu_app_start` and `cpu_app_maskrom` | Same |
| Haptic request | `hmi_test haptic 47 300` ends with `RET: 0`: the initialized service accepted the request into its queue; qualification only, since the lab baseline firmware predates `hmi_test` | Same |
| Desktop | `cpu_app_start` or installer-retained `cpu_app_maskrom` active | CPU app active |
| Uptime | Record uptime and observer clock | Uptime advances with elapsed time; five seconds of sampling skew allowed |
| Embedded tests | `unit_tests`, bounded to 60 seconds | — |

The first Linux-running runtime group runs after standalone testing and before Linux device checks.
All three runtime groups are mandatory. Independent checks continue after a local
failure; only the final uptime comparison depends on the initial uptime sample.
Missing output, timeout, incomplete embedded test groups or `FAILED` fail the
corresponding check. `charger.enabled` must be exactly `0` or `1`.

The firmware exposes one aggregate `unit_tests` command for MinUnit's self-check,
circular buffer, NVM and Clay suites. Record one invocation with its executed
case names and final firmware status. NVM tests write and remove `ut_*` keys;
fo-lab restores the baseline NVM snapshot after the job.

Allure receives firmware provenance, bounded command responses and parsed
results. Sanitized command logs and decoded probe/programmer transcripts are
included in report evidence. See [REPORTING.md](REPORTING.md#evidence).

These tests cover software-visible interfaces and embedded tests. Physical button
actuation, audio, haptics and USB-PD partner negotiation require dedicated
fixtures and are outside the implemented runtime checks. Standalone MCU smoke
modes are described in [SUITES.md](SUITES.md).

`dmesg` is collected once per MCU checkpoint as diagnostic evidence alongside
the runtime checks. Errors, warnings and log collection failures are attached;
there is no separate log-health result. Haptic success does not confirm the
asynchronous I2C operation completed or that the actuator physically vibrated.
