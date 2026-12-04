# The device: MCU, CPU, Linux, updates

An orientation for someone who has not worked with Flipper One before. It
says how the parts fit and where the authoritative description of each part
lives. Product documentation is the
[developer portal](https://docs.flipper.net/one); several of its pages
describe a plan rather than the shipped state, so check a claim against the
build you actually have.

## Two computers in one case

| | CPU | MCU |
|---|---|---|
| Chip | Rockchip RK3576 | Raspberry Pi RP2350B |
| Runs | Flipper OS, a Debian-based Linux | Firmware on FreeRTOS |
| Owns | USB, HDMI, M.2, Wi-Fi, Ethernet, audio, storage (UFS and microSD) | The LCD and its backlight, buttons, touchpad, haptics, all LEDs, headphone jack events, battery and charging, USB-C CC lines, power states, the power-on sequence of the CPU |

The MCU is always on while the device is on; the CPU is not. Consequences
that surprise newcomers:

- **Linux does not start by itself.** The MCU powers the CPU only while its
  `cpu_app_start` app runs. After the MCU boots, after a shutdown and after a
  Linux `reboot` the device waits for the user (in the MCU desktop or in the
  boot menu).
- **The screen belongs to the MCU.** The panel is 256×144 with 64 grey
  levels. What it shows is the MCU desktop, the boot menu or the Linux UI;
  the latter two are frames the CPU sends to the MCU, not a display the CPU
  drives.
- **The power button always belongs to the MCU**, so it works when Linux is
  frozen. The power menu changes with the state: with Linux off it starts the
  OS or switches the device off; with Linux running it stops or reboots the
  CPU, not the MCU.
- **The device USB port changes owner.** In MCU mode (Linux off) the MCU's
  own USB device is on the port; when the CPU starts, it takes the port over.
  A tool that talks to the MCU over USB therefore works only with Linux off;
  the Debug Probe consoles work in both states.
- **Resetting one side does not reset the other.** A Linux restart, an MCU
  reset and a power loss have different expected outcomes; say which one a
  test or a bug report is about.

States a device passes through: off (ship mode) → MCU mode → boot menu →
a Linux profile, and back. "MCU mode" is the name used across the
documentation for "MCU running, CPU off".

Sources: portal pages *MCU firmware → Architecture* and *MCU↔CPU
interconnect*; in the `flipperone-mcu-firmware` repository,
[`AGENTS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/AGENTS.md) and
[`scripts/agent_tools/AGENT_TOOLS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/agent_tools/AGENT_TOOLS.md)
(sections "Seeing and pressing" and "Starting and stopping Linux").

## How the two sides talk

| Link | Direction and purpose |
|---|---|
| SPI | CPU → MCU: display frames |
| I2C | CPU is master and sends commands (LEDs, haptics, state); MCU is slave and supplies input events and status through a register map |
| Interrupt line | MCU → CPU: new events are waiting |
| UART | The Linux console is wired to the MCU as well as to the debug port |
| BOOT lines | The MCU can hold the CPU in Maskrom, and selects the CPU boot source |
| Shared I2C bus | Power and USB-C chips reachable from both sides; only one side may drive them at a time |

Exact formats, addresses and the consumers that must change together are in
[platform](platform.md).

## Hardware revisions

Two board revisions are in use, and they take different MCU firmware:

| Board | MCU firmware target | Kernel device tree |
|---|---|---|
| F0B0C1 | `f1` | `rk3576-flipper-one-rev-f0b0c1` |
| 2.F0B1C2 | `f2` | `rk3576-flipper-one-rev-f0b1c2` |

Button combinations, the USB identity in boot mode and the indicator LEDs
differ between them. Before applying a procedure, check which revision it was
written for. The portal page *MCU firmware → Firmware update* shows how to
tell the boards apart.

Ports, radios, battery and expansion are listed on the portal page *Tech
specs*. That page marks several values as not final; a preliminary value is
not a limit to test against.

## Linux

Flipper OS is built by `flipperone-linux-build-scripts` from the kernel
(`flipper-linux-kernel`), U-Boot (`u-boot`) and a Debian root filesystem with
overlays. A build is published as an **update bundle** whose manifest pins
the revision of every component it was assembled from: kernel, U-Boot and
the Rockchip blobs, boot menu, installer, Recovery OS, FlipCTL, the profile
tools and the MCU firmware. Profiles ship in it as packs: Minimal as a full
one, the others as increments over it. A bundle is the unit that is installed
and tested, so identify a device by the bundle build, the kernel release and
the active profile, not by the kernel alone. Both a mainline kernel and a
Rockchip BSP kernel are built; a capability that works on one is not thereby
supported on the other. The component list and the
branches a qualified bundle must come from are in
`src/fone_testing/domains/firmware/candidates.py` of this repository.

### Boot chain

Power-on → MCU powers the CPU → bootloader → boot menu → the selected
profile. Two boot menus exist in the code base: the one in U-Boot, driven by
the device buttons, and a newer one that is itself a small Linux started in
Falcon mode with the FlipCTL UI. The newer menu starts a profile either by
`kexec` (works always) or by `pivot` (faster, requires the same kernel and
device tree). Which menu and path a given image uses must be observed on that
image.

Other entry points: **Recovery OS**, a minimal Linux kept on UFS apart from
the profiles, and **Maskrom**, the CPU's boot ROM, in which a loader is sent
over USB. The MCU can put the CPU into Maskrom (`cpu_app_maskrom`, or the
Settings menu).

### Profiles

A profile is a bootable system of its own: a Btrfs subvolume mounted as `/`
with its own kernel, packages and configuration. `/home`, `/var/log`,
`/var/cache` and `/boot` are shared between profiles. A **snapshot** is a
read-only saved state; it cannot be booted, a profile is created from it. A
**stock snapshot** is the preinstalled read-only state a profile starts from.

Stock profiles of a full image: Minimal (always installed, the others derive
from it), No Graphics, Desktop, Router and TV Media Box. Which of them a
device has depends on what was selected at installation.

The tools are shell scripts from `flipperos-btrfs-tools`, installed under
`/usr/local/sbin`: `list-profiles`, `create-profile`, `rename-profile`,
`delete-profile`, `create-snapshot`, `list-snapshots`, `send-snapshot`,
`receive-snapshot`, `check-profile`, `update-profile`, `migrate-profile`,
`set-boot-order`, `boot-profile`. That repository's `README.md` explains the
part that is not obvious: there is no "default profile" marker, the boot
order of the entries is the state, and a kernel that fails to boot three
times sorts last by itself.

"OS profile" (system content) and "execution profile" (which tests run) are
different things; see `docs/reference/terms.md` in this repository.

## FlipCTL

FlipCTL is the user interface of the device under Linux: status, settings,
system actions and applications on the built-in panel.

- The implementation the system tests exercise is the Slint one, developed in
  **`flipctl-slint`** (Rust and Slint). It renders to the panel through
  DRM/KMS, reads the buttons through evdev, and serves a browser view of the
  same screen with an input endpoint on localhost. Its UI library is meant to
  be shared with the installer and the Linux boot menu.
- The portal page *FlipCTL* describes the original concept (a daemon with an
  HTML UI rendered by a headless browser). Results obtained on one
  implementation or display path do not carry over to another.
- An **app** is an ordinary Wayland client hosted by FlipCTL's headless
  compositor, shipped as an AppImage bundle or as a script;
  `flipctl-slint` `docs/apps.md` is the guide, `flipctl-apps` holds the
  catalogue the App Manager installs from.
- `flipctl` is the repository where FlipCTL issues are tracked.

The interfaces the tests exercise (IPC socket, frame stream, App Manager
endpoints) are listed in `docs/automation/product-functions.md` of this
repository, with links to their source.

## How things are updated

| What | Paths | Read |
|---|---|---|
| Linux, fresh install | **Flipper OS Installer**: put the CPU into Maskrom, send the installer loader over USB, then choose the channel (Release, Release candidate, Nightly, Dev), the build, the target storage (UFS or microSD) and the profiles on the device screen. The installer downloads over Ethernet. Reprovisioning UFS erases it | Portal *How to install a Linux image* |
| Linux, from a card | Write a full image to a microSD card. UFS boots first, so a bootable UFS hides the card | Same page |
| Linux, in place | `update-profile` moves a profile to a newer build's stock and keeps the user's changes; `--rollback` returns to the previous root. Inside a profile `apt` works as usual, with a backup offered before packages change | `flipperos-btrfs-tools` `README.md` |
| MCU firmware, normal | Copy a UF2 over USB while the MCU is in BOOTSEL, entered from the MCU menu or with a button combination that depends on the board revision | Portal *MCU firmware → Firmware update* |
| MCU firmware, bricked | The same BOOTSEL path with the recovery UF2, which also rewrites the partition table | MCU firmware `README.md` |
| MCU firmware, development | Over SWD through the Debug Probe, into slot A or B | `flipperone-mcu-firmware` [`scripts/agent_tools/AGENT_TOOLS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/agent_tools/AGENT_TOOLS.md), "Firmware slots and SWD" |
| MCU firmware, from Linux | [`scripts/updater.py`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/updater.py) of `flipperone-mcu-firmware` writes over I2C. This is a developer path: the installer does not write the MCU payload of a bundle, so do not describe it as a user update | This repository's `docs/automation/product-functions.md`, "MCU update availability" |
| Debug Probe firmware | UF2 in the probe's own BOOTSEL | `flipperone-debug-probe` `README.md` |

Things that go wrong around updates:

- **Bundle coherence.** Linux, bootloader and MCU firmware of one bundle are
  meant to work together. Mixing parts of different builds can fail in ways
  that look like a hardware or network fault.
- **The channel is the source of an image**, not a test set or a schedule.
- **A regular MCU image starts only through a flash-update boot.** Writing it
  another way and resetting gives a silent MCU; see [firmware](firmware.md).
- **An MCU update from a lab's flashing path proves the lab's path**, not a
  user-facing update.
- **After any update, read the versions back from the device** (Linux build
  and kernel, active profile, MCU `device_info`) instead of trusting the file
  name of what was written.

## Looking at a device

The Debug Probe attaches to the debug port and gives SWD for the MCU plus
four serial ports: CPU console, MCU CLI, MCU log and the probe's own CLI.
Baud rates differ between probe firmware versions; take them from
`flipperone-debug-probe` `README.md` for the version in use. From a
development machine,
[`scripts/agent_tools/f1.py`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/agent_tools/f1.py) of
`flipperone-mcu-firmware` wraps all of it: screenshots, button presses, both consoles, starting and stopping
Linux.

On a lab device none of this is done by hand: fo-lab owns the probe and the
consoles, see [the stand](stand.md).
