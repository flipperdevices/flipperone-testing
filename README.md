# fo-lab-sandbox
Sandbox for the fo-lab prototype (fake Flipper One lab runners)

`managed-state` is a manually dispatched acceptance workflow on `fone-lab`.
Its MCU and Linux jobs lease the real DUT in turn, call `fo state`, verify the
runtime identity and run a strict CLI/SSH check. `ready.json` is saved for each
suite. The current stand baseline is MCU `93d73772` and Linux rootfs `1178`/Desktop.
`mcu` leaves CPU power unchanged; it does not require a firmware upgrade.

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
