# fo-lab-sandbox
Sandbox for the fo-lab prototype (fake Flipper One lab runners)

`managed-state` is a manually dispatched acceptance workflow on `fone-lab`.
Its MCU and Linux jobs lease the real DUT in turn, call `fo state`, verify the
runtime identity and run a strict CLI/SSH check. `ready.json` is saved for each
suite. These jobs keep MCU `0820ee6-dirty` and Linux rootfs `1178`/Desktop.
`mcu` leaves CPU power unchanged; it does not require a firmware upgrade.

For jobs that install other versions, first `fo upload` the pinned artifacts,
then `fo prepare dut0 --manifest versions.json --state mcu|linux`.
This additionally needs a qualified programmer and cached restoration baseline
in the lab host configuration. The state acceptance workflow does not flash.
