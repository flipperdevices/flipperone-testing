# MCU and Debug Probe firmware

There are two different RP2350 boards: the MCU inside the device and the MCU
of the Debug Probe. Their firmware, their BOOTSEL devices and their consoles
are different. `mcu-cli` and `probe-cli` are not interchangeable names.

Paths below are relative to the root of the named repository on its default
branch, not to this skill. A local clone on an older branch may lack them.

## MCU firmware

`flipperone-mcu-firmware`, branch `dev`. Its [`AGENTS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/AGENTS.md) is the entry point
and is kept current by the firmware team: layout, build, tests, pull request
steps and the rules that are easy to get wrong. Read it instead of this file
for anything inside the repository. Further detail: `docs/TARGETS.md`,
`CONTRIBUTING.md`, `.github/copilot-instructions.md`.

What matters from the outside:

- **Targets are `f1` and `f2`**; `f2` inherits `f1`. The runtime target in
  `device_info` is a number (`2`), not the string `f2`. Which target CI
  exercises on hardware is defined in the workflows, do not assume every
  target has hardware coverage.
- **Versions are pinned in the build files** (toolchain, SDK, picotool). Read
  them in `CMakeLists.txt`, `toolchain.json` and the build workflow; a Pico SDK
  that happens to sit next to the clone is not necessarily the pinned one.
- **Two image kinds.** The regular firmware image is a try-before-you-buy
  (TBYB) image: the boot ROM starts it only through a flash-update boot, and
  the firmware then commits itself. Writing it over SWD and doing a plain
  reset gives a silent MCU although verification passed. `-DFW_RECOVERY=ON`
  builds `recovery.uf2`, which holds the partition table and firmware in one
  UF2 without TBYB. Slot selection and the SWD procedure are described in
  [`scripts/agent_tools/AGENT_TOOLS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/agent_tools/AGENT_TOOLS.md),
  section "Firmware slots and SWD".
- **Flash layout** comes from `targets/partition_table.json`;
  `targets/memory_flash.incl` and `targets/flash.tcl` are generated from it.
  The official UF2 is slot-relative. Converting it to a physically addressed
  image for SWD is owned by fo-lab (`fo_lab/programmers/mcu_ab.py` in
  `flipperone-github-runner`, also packaged in its offline tools), not by
  copies elsewhere. An NVM snapshot belongs to one MCU unique ID and must not
  be written to another device.
- **Host power after a firmware update has changed between revisions.** Check
  the revision being flashed before relying on the MCU to switch the Linux
  host back on.
- **Updating the MCU from Linux** uses `scripts/updater.py` over the I2C
  register map. Its register offsets and enumerations duplicate
  `applications/services/i2c_intercom/i2c_registers_map.h` and must be kept in
  step with it. See [platform](platform.md) for the other consumers of that
  header.
- **Tests.** Firmware unit tests run on a real device
  (`applications/debug/unit_test_app`, command `unit_tests`), driven by
  `scripts/testops.py`. `testops.py sanity` compares the first eight characters
  of the commit, so a seven-character `git rev-parse --short` gives a false
  mismatch. Host-side tests exist only for the Python tooling
  (`scripts/agent_tools/tests`, `scripts/toolchain/tests`).
- **Pull request builds are also tested by the system tests.** The firmware
  build can dispatch a workflow in `flipperone-system-testing` and wait for
  its receipt; see [testing](testing.md). Read the build workflow of the
  revision at hand to see which path a pull request takes.
- **Driving a device from a development machine**: screen, buttons, consoles,
  logs, the Linux host, SWD and flashing are wrapped by
  [`scripts/agent_tools/f1.py`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/agent_tools/f1.py).
  [`AGENT_TOOLS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/agent_tools/AGENT_TOOLS.md) in the same directory lists
  the commands, the port roles, the safety rules and the known pitfalls. Do
  not restate it here.

Choose the check by the change: Python tooling → its host tests; firmware C →
a build of the affected target and the device tests that cover it; a workflow
→ the workflow and the fo-lab contract it relies on.

## Debug Probe firmware

`flipperone-debug-probe`, branch `dev`, releases on `v*` tags. An RP2350
CMSIS-DAP probe with four serial ports: CPU console, MCU CLI, MCU logs and the
probe's own CLI. `README.md` describes the ports and their baud rates.

- Target `targets/f150`. The firmware runs from RAM.
- `applications/services/cli/` is the probe CLI over USB CDC;
  `applications/services/{dap,uart0_to_cdc,uart1_to_cdc,usb}/` are the SWD and
  UART bridges; `targets/f150/furi_hal/furi_hal_usb_cdc.c` is the CDC HAL.
- From firmware 0.7.0 the USB serial number is unique per probe
  (`f1_debug_xxxx_`) and can select a probe in OpenOCD. Older firmware reports
  the same serial on every probe, so identity must come from the physical port.
- The probe's Pico SDK pin is independent of the MCU firmware's pin. Do not
  build one with the other's SDK because the path matches.

## USB identities

Vendor and product IDs tell which side of the device is on the bus. The
authoritative values are in `scripts/agent_tools/constants.py` of the MCU
firmware and in `fo_lab/devices/` of `flipperone-github-runner`:

| Device | Meaning |
|---|---|
| Debug Probe | The probe's own USB device: CMSIS-DAP plus the four CDC ports |
| MCU USB | Visible on the device connector only while the USB mux points at the MCU, that is while Linux is off |
| Linux USB gadget | Linux is running |
| RP2350 BOOTSEL | The MCU or the probe is in its boot ROM |
| Rockchip Maskrom | The CPU is in Maskrom; it has no serial number, so it can be tied to a device only by the physical port |

An empty device connector does not mean a dead board: the criterion is a live
MCU CLI.
