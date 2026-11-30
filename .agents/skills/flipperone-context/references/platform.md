# Linux, U-Boot and hardware contracts

Flipper One is a Rockchip RK3576 running Linux plus a Raspberry Pi RP2350 MCU.
The MCU owns the display, buttons, touchpad, LEDs, haptics, battery and power
sequencing, stays alive while the CPU is off, and takes part in booting it.
A separate Debug Probe gives SWD and the consoles of both chips.

Paths below are relative to the root of the named repository.

## Changes that cross a repository boundary

| Contract | Owner, then the consumers to check |
|---|---|
| MCU I2C register map, CPU state, IRQ | `flipperone-mcu-firmware`: `applications/services/i2c_intercom/i2c_registers_map.h`. Consumers: `flipper-linux-kernel` `include/linux/mfd/flipper-one-mcu.h`; button bits are duplicated by hand in `u-boot` `drivers/input/flipper_one_btns.c` |
| SPI display frames | `flipperone-mcu-firmware`: `lib/drivers/spi_get_frame` and the GUI service. Senders: `flipper-linux-kernel` `drivers/gpu/drm/tiny/flipper-one-display.c`, `u-boot` `drivers/video/flipper-one-display.c` |
| Board device tree, pins, overlays | `flipper-linux-kernel`: `arch/arm64/boot/dts/rockchip/rk3576-flipper-one*`. Copy: `u-boot` `dts/upstream/src/arm64/rockchip/rk3576-flipper-one-rev-*.dts`; U-Boot-only properties in `arch/arm/dts/*flipper-one*-u-boot.dtsi` |
| Power, USB-C, UCSI | `flipperone-mcu-firmware`: `applications/services/{pd,power,usb_mux,i2c_negotiator}`. Linux: `drivers/usb/typec/ucsi/ucsi_flipper_one.c` and the drivers of the shared I2C bus |
| MCU RPC messages | `flipperone-mcu-protobuf`, a submodule of the MCU firmware at `assets/proto` |

The kernel device tree is the source of the board description. U-Boot keeps a
separate copy that has already diverged: compare the two by diff and port by
hand, do not assume a change travels automatically. Before changing a wire
protocol, find every consumer.

Linux and the MCU both have drivers for the power and USB-C chips on the shared
I2C bus. The overlay `rk3576-flipper-one-i2c2-free` disables the CPU-side
devices to hand the bus to the MCU. A driver on both sides does not mean both
may drive the chip at once.

Read addresses, bit fields and register offsets in the current headers and
device tree. Do not reconstruct them from memory or from this file.

Resetting only the MCU does not switch Linux off, and both sides then
re-establish their state. Errors on the shared bus right after such a reset
are described in `flipperone-mcu-firmware`
[`scripts/agent_tools/AGENT_TOOLS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/agent_tools/AGENT_TOOLS.md);
read it before reporting them as a regression. USB identities of each side
are listed in [firmware](firmware.md#usb-identities).

## Linux kernel

`flipper-linux-kernel`, branch `flipper-devel`, with `torvalds/linux` as
upstream. The branch is curated and rebased, not append-only, and carries
commits tagged `WIP:`, `[DEBUG]` or `HACK`: read `git log` before building on
one of them.

Places to start: `drivers/mfd/flipper-one-mcu.c`, the Flipper input, haptic and
LED drivers, the tiny DRM display driver, `arch/arm64/boot/dts/rockchip/`.
The Flipper drivers are plain `tristate` symbols without defaults, and the tree
carries no Flipper defconfig: the build configuration, packaging and system
overlays belong to `flipperone-linux-build-scripts`.

The kernel revision of a checkout says nothing about the kernel installed on a
device.

On a case-insensitive filesystem (the macOS default) `git status` reports
about a dozen files as modified that differ only by letter case, for example
`xt_CONNMARK.h` and `xt_connmark.h`. They are artifacts of the filesystem, not
edits: do not stage, stash, reset or "fix" them. Build the kernel on Linux or
on a case-sensitive volume. Still check any other modified file; not every
dirty path is a case collision.

## U-Boot

`u-boot`, branch `rk3576`. Places to start:
`configs/flipper-one-rk3576_defconfig`, `include/configs/flipper-one-rk3576.h`,
`arch/arm/mach-rockchip/rk3576/`, `drivers/video/flipper-one-display.c`,
`drivers/input/flipper_one_btns.c` (buttons polled from the MCU over I2C and
presented as a keyboard).

Build instructions are in `doc/board/rockchip/rockchip.rst`; they need an
AArch64 compiler and the Rockchip BL31 and DDR blobs from `rkbin`, whose
versions depend on the revision being built. Read the boot flow, the console
setup and the `bootph-all` properties in the defconfig and device tree; the
display nodes carry `bootph-all` so the framebuffer is reserved before
relocation.

The pull request template in that repository is upstream's "use the mailing
list" notice. It does not describe how this fork is developed.

## Hardware

`flipperone-hardware` holds a README, pictures and links; the PCB sources live
in Altium 365 and are not in the repository. Board revisions are named in the
device tree file names. Product specifications are on the
[developer portal](https://docs.flipper.net/one).
