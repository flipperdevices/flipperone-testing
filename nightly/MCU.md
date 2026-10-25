# MCU checks in nightly

The same local nightly job installs both Linux and MCU from the latest successful
dev update bundle. The bundle pins their exact revisions. The MCU's component
build must also have succeeded, and the f2 UF2 checksum must match both manifests.
The MCU commit may remain unchanged across multiple fresh Linux bundles.

The runner downloads the official dev partition table pinned by the converter's
SHA-256. Its publishing commit may differ from the firmware commit because
Buildbot firmware and GitHub dev artifacts are published independently. The single
qualified A/B converter lives in `fo-lab`; nightly invokes its standalone offline
archive, never a copied converter or a private Python import. The tool's
`mcu-image --describe` command supplies the qualified table SHA-256 and layout.
Selection records that policy and the archive SHA-256. A different tool at download
time is rejected. Unknown tables and malformed UF2s fail before upload or flashing.

The converter places firmware in slot A, invalidates slot B and preserves the
Data/NVM boundary at `0x10f02000`. Nightly verifies the conversion receipt against
both input hashes, output bytes/hash and selected policy before atomically publishing
`mcu-swd.uf2`. Conversion itself has no hardware access. See the
[fo-lab converter](https://github.com/flipperdevices/flipperone-github-runner/blob/dev/fo_lab/programmers/mcu_ab.py)
and the runtime image preparation instructions in the repository README.
Previously saved selections without converter provenance must be selected again.
The runtime commit string is read from the verified UF2 and checked against the
full source revision, accommodating the builders' different SHA abbreviation
lengths while keeping an exact runtime identity assertion.

The job leases the probe and DUT USB connectors and uses `fo upload` / `fo prepare`
for both components. fo-lab verifies cached fallback images before writes,
performs SWD readback verification and checks runtime identities. Its cleanup
restores the original MCU, NVM snapshot and Linux after the lease is released.

The collection retains these 11 MCU cases alongside Linux and Wi-Fi checks:

| Check | Before Linux workloads | After planned Linux reboot |
| --- | --- | --- |
| MCU write/readback | Exact desired SHA-256 and selected runtime identity | — |
| Firmware and hardware UID | Selected commit, clean build, target 2, original UID | Same identity and UID |
| Heap | Complete nonzero heap accounting, valid minimum and largest block | Same accounting checks |
| Power | State, battery percentage/voltage and finite temperature/USB readings | Same property checks |
| Desktop | `cpu_app_start` or installer-retained `cpu_app_maskrom` remains active | CPU app remains active |
| Uptime | Record MCU uptime and observer clock | Uptime advances with elapsed time, allowing five seconds of sampling skew |
| Embedded tests | `unit_tests`, bounded to 60 seconds | — |

The existing pre-install MCU baseline is retained as the hardware-UID reference.
The two MCU runtime groups are mandatory completion phases; failures remain
visible in Allure and fail qualification while independent checks continue.
Only the final MCU uptime comparison depends on the initial uptime sample.
Missing output, a timeout, incomplete
unit-test groups or `FAILED` cannot pass.
The first MCU group runs immediately after installation, before Linux device
smoke checks. Linux inventory uses read-only privileged access and records RGB
attribute permissions/read errors; it still requires all three color channels.

The firmware's `unit_tests` command runs MinUnit's self-check, circular buffer,
NVM and Clay suites. NVM tests write and remove their `ut_*` test keys; the stand's
baseline NVM snapshot is restored after the job. The firmware currently exposes
one aggregate command, so Allure records one atomic embedded-suite invocation
with the executed case names and final firmware status. It does not manufacture
individual passing firmware cases from partial output.

Allure receives the selected firmware provenance, finite command responses and
parsed results. Complete sanitized command logs and decoded probe/programmer
transcripts are embedded under Global Attachments and in `run-evidence.zip`,
as well as the workflow artifact. `charger.enabled` must be exactly `0` or `1`;
invalid or missing flags fail even when the battery percentage looks valid.
These checks validate software-visible interfaces and embedded tests;
physical button actuation, audio, haptics and USB-PD partner negotiation require
additional fixtures and are outside this initial MCU coverage.
