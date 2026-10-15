# Manual Linux peak-smoke qualification — 15 October 2026

The shortened profile **passed all 10 phases and 63 device checks** on the latest
successful dev bundle. Independent baseline restoration **passed all 19 checks**.
The workflow generated and attached its English HTML report. Its overall result
is **failure solely because S3 publication had no configured credentials**.
No schedule is enabled.

- [Actions run 38740590181](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38740590181),
  attempt 1, tested commit `38e20ab5bb143377cde673936a0535209a6a4966`, lease `575ca2f90ae5`.
- [Results artifact](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38740590181/artifacts/11975233965):
  open `report/index.html` after download. Retention is 14 days.
- [Archived qualification and restoration evidence](2026-10-15-peak-smoke.json).
- Dispatch 13:11:22 UTC; qualification finished 13:21:10; job finished 13:21:17.
  Dispatch to job completion: **9 min 55 s**. Dispatch to healthy baseline: **16 min 2 s**.

## Candidate and test coverage

The resolver selected [dev bundle 97](https://linux-images.flipp.dev/#/builders/14/builds/97),
Desktop rootfs `1228`, kernel `7.3.0-rc7-gd66a9f4f3efa`, kernel SHA
`d66a9f4f3efa5f14df5db733ef77f8abe68c371a`. The downloaded bundle's SHA-256 is
`f2b639630a1b0d727d810a1eee980969c93bf0d92385daa2780a3c7774560684`.
The DUT is `fone01`, Flipper One F0B1C2 with 8 GiB RAM and UFS. The suite installs
the candidate through fo-lab and retains the original MCU firmware.

| Check | What it does | Actual result |
| --- | --- | --- |
| CPU | stress-ng arithmetic checks on all eight cores for 60 s | PASS; 60.04 s; 59,962 bogo ops; peak temperature across telemetry 84.076 °C |
| RAM | 45 s verified VM workload, two workers sharing 512 MiB; then one complete 16 MiB memtester pass | PASS; 53.099 s on DUT; all 18 integrity checks completed |
| UFS | One 128 MiB temporary-file write and full CRC32C read verification; no repeated timed writes | PASS; 134,217,728 bytes written and verified; fio command 1.805 s; 191.62/253.47 MiB/s write/read |
| Ethernet | Two TCP streams for 60 s in each direction, sequentially | PASS; 941.38/941.38 Mbit/s received |
| Kernel selftests | Process descriptors (`pidfd`), memory barriers (`membarrier`, single/multi-thread), restartable sequences (`rseq`) | All four binaries passed; 38 TAP cases, no skips/failures; rseq exit 0 without TAP output |
| Devices | Driver initialization and device nodes before load, after load, and after reboot | 21 checks × 3 = 63 passes |
| Reboot | Planned reboot, changed boot ID, unchanged candidate identity, repeated health checks | PASS; phase 36.612 s |

Memory and storage checks cover their allocated regions. The device checks do not
prove functional audio playback, radio association/pairing, display output, or
traffic on both physical Ethernet ports. One-minute measurements are diagnostic;
there are no performance-regression thresholds or claims of endurance coverage.

## Diagnostic findings

There were no console faults or matches against the selected critical kernel
signatures. The run is nevertheless not warning-free:

- I²C bus recovery: zero initially, **three new recoveries under load**, and one
  in the new boot log after reboot. The message does not identify the device
  holding the shared bus low.
- RX dropped-counter delta: **89**, with RX/TX error deltas zero.
  TCP retransmits: **2159 forward / 0 reverse**.
- Initial and reboot logs include the existing module-request WARN, 30 HDMI
  ASoC errors, Bluetooth timeout, UCSI failure and USB reset.

The earlier intermittent dev boot panic remains documented in the
[long-profile qualification](2026-10-15.md); this successful boot does not resolve it.

## HTML and publication

The 28,031-byte HTML is entirely English and exactly matches regeneration from
the downloaded evidence. SHA-256:
`a7f342639d4a1792492a51ff642c16b6e646a202c017cdcf56e50d72a1dfdff7`.
It contains the actual commands, durations, measurements, telemetry, diagnostic
findings and coverage limits. Raw UART captures and credentials are excluded.

The publisher recorded `NoCredentialsError` at the upload stage. No S3 object or
verified public URL was produced. The intended destination is
`bsb-qa-runners-crash-reports`, region `eu-central-1`, key
`runner-logs/fo-lab-sandbox/linux/38740590181/1/index.html`.
The operator will configure `QA_AWS_ACCESS_KEY_ID` and `QA_AWS_SECRET_ACCESS_KEY`.
A subsequent manual run must verify live publication; the HTML remains available
in this run's Actions artifact despite the publication failure.

## Restoration and implementation validation

Provisioning completed at **13:27:17 UTC** and fresh health passed at
**13:27:24 UTC**. The stand is free with no jobs, leases or queued requests.
MCU `93d73772` (clean, target 2), Desktop/rootfs `1178`, and kernel
`7.3.0-rc2-g28eede17bed1` match the original baseline. All 19 checks in
[check_restore.py](../check_restore.py) passed, including ordering after job
completion. The existing USB-mux driver advisory is unchanged.

Restoration is correlated by timestamps because the service's provisioning report
does not retain the completed lease ID. The workflow HTML is generated before
post-job cleanup and therefore correctly leaves restoration pending; this
separate audit supplies its confirmation.

The final code has 122 passing unit tests and 131 passing subtests locally.
The full pre-hardening suite (119 tests) passed in the deployed Linux image;
all 32 controller/report tests also passed there after commit `18b8854` fixed
partial evidence downloads. That follow-up changes evidence collection and was
validated with failed/timeout transfers and HTML generation, not another DUT run.
Both workflows passed actionlint. See [reporting conventions](../REPORTING.md)
for the implemented result contract and recommended follow-up work.
