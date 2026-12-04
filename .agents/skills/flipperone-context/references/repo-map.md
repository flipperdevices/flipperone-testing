# Repository map

All repositories are in the `flipperdevices` GitHub organization. Branch
names are the default development branches; verify the branch and HEAD of the
clone you actually work in.

## Who owns what

| Repository | Branch | Owns | Start from |
|---|---|---|---|
| `flipperone-system-testing` | `main` | Product checks for Linux, MCU and their integration, the test framework, execution profiles, reports, testing process documentation | `README.md`, `docs/README.md`, `docs/reference/architecture.md` |
| `flipperone-github-runner` | `dev` | **fo-lab**: device pool, leases, runner slots, job containers, DUT control, flashing and restore, UART capture, runner acceptance, shared job images, offline tools | `README.md`, `docs/architecture.md`, `docs/dut-preparation.md`, `docs/logging.md` |
| `flipperone-mcu-firmware` | `dev` | RP2350 MCU firmware: display, input, LEDs, power, USB-C, on-device unit tests, updater, agent tools | [`AGENTS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/AGENTS.md), `docs/TARGETS.md`, [`scripts/agent_tools/AGENT_TOOLS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/agent_tools/AGENT_TOOLS.md) |
| `flipperone-debug-probe` | `dev`, releases on `v*` tags | Debug Probe firmware: CMSIS-DAP and four serial ports | `README.md` |
| `flipper-linux-kernel` | `flipper-devel` | RK3576 Linux kernel, board device tree, MCU, display, input, power and USB drivers | `arch/arm64/boot/dts/rockchip/rk3576-flipper-one*`, `drivers/mfd/flipper-one-mcu.c` |
| `u-boot` | `rk3576` | Bootloader, board defconfig, boot menu, MCU buttons and display | `configs/flipper-one-rk3576_defconfig`, `doc/board/rockchip/rockchip.rst` |
| `flipperone-linux-build-scripts` | `dev` | Production of Linux images, system overlays and profiles; issues for the Linux image and system integration | Its own documentation |
| `flipperone-mcu-protobuf` | `dev` | MCU RPC protocol; submodule of the MCU firmware at `assets/proto` | — |
| `flipctl-slint`, `flipctl`, `flipctl-apps` | `dev` | FlipCTL user interface and runtime, its issue tracker, and the application catalogue | Links in system-testing `docs/product/flipctl.md` and `docs/automation/product-functions.md` |
| `flipperos-btrfs-tools`, `flipperos-installer` | `dev` | Profile and snapshot tools on the device; the Linux installer and its bundle handling | Links in system-testing `docs/automation/product-functions.md` |
| `PD-usb-tests` | `main` | Separate USB-PD test framework on an Acroname switch | `README.md`, `docs/bench-layout.md` |
| `flipperone-hardware` | `dev` | README, pictures and links; PCB sources are in Altium 365, not in the repository | `README.md` |
| `flipperone-docs` | `public-release` | Source of the [developer portal](https://docs.flipper.net/one) | — |

`fbtng-corelibs` is the Flipper core library used as a submodule by both
firmware repositories. The MCU firmware also vendors FreeRTOS, nanopb,
pico-kvstore, RTT and micro-ecc as submodules: do not edit vendored code as if
it were project source.

Trackers per area (MCU, Linux, UI, hardware, mechanics, testing) are listed in
system-testing `docs/process/workflow.md` and `docs/process/issues.md`.

## How they connect

```mermaid
flowchart LR
  mcu[MCU firmware] <-->|I2C registers, SPI display| kernel[Linux kernel]
  mcu <-->|buttons, display| boot[U-Boot]
  kernel -->|device tree, ported by hand| boot
  probe[Debug Probe] -->|SWD and UART| mcu
  probe -->|CPU console| kernel
  build[linux-build-scripts] -->|update bundle: Linux, U-Boot, MCU| syst
  lab[fo-lab: leases, flashing, restore] -->|controls the DUT through| probe
  syst[system-testing: product checks] -->|consumes a lease, asks for state and preparation| lab
  mcubuild[MCU firmware build] -->|UF2 of a pull request| syst
  mcubuild -->|UF2 for on-device unit tests| lab
  lab -->|job images, offline tools| syst
  syst --> report[Allure, evidence, TestOps]
```

An update bundle is a coherent set of Linux image, bootloader and MCU firmware.
A defect that appears only with one bundle can be a defect of its composition
rather than of a single component, so record the bundle identity with the
observation. What a bundle contains and how each part is updated is in
[the device](device.md).

## Names that differ from the repository name

- **fo-lab** is the service and Python package (`fo_lab`) inside
  `flipperone-github-runner`; `fo` is its client inside a job.
- `flipperone-system-testing` was called `fo-system-testing`, and before that
  `fo-lab-sandbox`. Old links and identifiers may still use those names.
- The USB-PD repository is `PD-usb-tests`, whatever a local clone is called.
