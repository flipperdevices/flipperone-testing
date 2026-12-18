# Flipper One FlipperOS 0.2.0 — RC Test Report

**Report date** — December 17, 2026<br>
**Device** — Flipper One `f2`<br>
**Latest build tested** — RC3 #181<br>
**Report status** — Draft

## 1. Summary

- Wi-Fi scanning and network status LEDs worked as expected in the tested scenarios.
- Retesting confirmed six fixes across FlipCTL, MCU version reporting and system recovery.
- Known issues affect external displays, audio devices, network connections and browser controls.
- The team agreed to defer extended power and battery testing until after release.

| Metric | Count |
| --- | ---: |
| Test variants across both builds | 522 |
| Passed | 415 |
| Fixes verified | 6 |
| Test variants with no final result | 78 |

Appendices A and B list the tested builds and the full results.

## 2. Test Results

Testing covered changes in FlipperOS 0.2.0, everyday tasks and how the software interacts with the hardware.

| Feature | Status | Result |
| --- | --- | --- |
| Startup and system controls | 🟢 Passed | Tests covered stock profiles, device buttons and repeated Linux start and stop cycles. |
| Desktop | 🟢 Passed | Tests covered launching applications, managing files and using a keyboard and mouse. |
| Wi-Fi Scanner | 🟢 Passed | All 20 test variants passed. |
| Status LEDs | 🟢 Passed | All 15 test variants passed. |
| FlipCTL controls | 🟡 Known issues | Some controls fail to respond, particularly after reconnection. |
| System updates | 🟡 Known issues | Channel selection works. Web Update may offer firmware that is already installed. |
| System recovery | 🟢 Passed | USB started automatically and the restored profile booted in the tested configurations. |
| Profile management | 🟢 Passed | Tests covered creating, renaming, saving and restoring profiles. |
| Storage and USB peripherals | 🟢 Passed | Tests covered file operations and connecting and reconnecting devices. |
| External displays | 🟡 Known issues | Some monitors and video modes can lose the picture. |
| Audio devices | 🟡 Known issues | The system may fail to detect audio outputs or wired headsets. |
| Networking | 🟡 Known issues | Wi-Fi configuration and reconnection have limitations. |
| Power and battery | ⚪ Partially tested | Extended checks remain outstanding. |

**Passed** applies only to the scenarios described.

## 3. Main Risks for Users

| Scenario | What users may experience | Known workaround |
| --- | --- | --- |
| Connecting an Acer V277U monitor | The screen may stay blank at the automatically selected resolution and refresh rate. | Select 1920×1080 at 60 Hz. |
| Switching between USB-C DisplayPort and HDMI | Kodi may show a black screen. | Restart Kodi. |
| Turning off Airplane Mode | Wi-Fi may stop working, interrupting access to network services. | None documented |
| Reconnecting to Web FlipCTL | The device may respond inconsistently to browser commands. | None documented |
| Starting the device with a headset connected | The headset or audio output may be unavailable. | No general workaround confirmed |
| Checking battery status | The home screen may show an outdated charge level or charging state. | None documented |

Appendix E lists all known issues and links to the corresponding GitHub reports.

## 4. Test Limitations

### Power and Battery

Development is ongoing. The deferred tests cover charging, discharging, power bank operation and transitions between power modes. Of the power and battery checks included in the totals, 48 passed and one was skipped.

### Coverage

The test suite covers core workflows and selected edge cases. The product map and test suite are still evolving. The report does not identify which features account for the 78 variants without a final result or how those gaps affect everyday use.

### Scope of the Findings

The results apply to the tested builds on Flipper One hardware revision `f2`. Changes in the final bundle may affect which results still apply.

## Appendices

<details>
<summary>A. Test Environment and Component Versions</summary>

| Parameter | Value |
| --- | --- |
| Device | Flipper One, hardware revision `f2` |
| Builds tested | [RC2 #177](https://github.com/flipperdevices/flipperone-update-bundles/blob/v0.2.0-rc2/bundle.yaml), [RC3 #181](https://github.com/flipperdevices/flipperone-update-bundles/blob/v0.2.0-rc3/bundle.yaml) |
| Methods | Manual and automated testing |
| Test run | [TestOps #64885](https://flipper.testops.cloud/launch/64885) |

### Component Versions

The table describes the latest tested build, [RC3 #181](https://cdn-update.flipper.net.flipp.dev/flipper-one/release-candidate/0.2.0-rc3-181/manifest.json).

| Component | Version | Source revision |
| --- | --- | --- |
| FlipperOS | `0.2.0-rc3` #181 | `887bc7ee` |
| MCU firmware | `0.2.0-rc3` | `ed8ef07c` |
| Linux kernel (mainline) | `7.4.0-rc6` | `dca9d97fa144` |
| Linux root filesystem | #1589 | — |
| FlipCTL | — | `dfb60940` |
| Boot menu | — | `a08eb006` |
| Installer | — | `a9e64a22` |
| Recovery | — | `331ab527` |

</details>

<details>
<summary>B. Test Statistics</summary>

| Outcome | TestOps status | Variants |
| --- | --- | ---: |
| Passed | PASSED | 415 |
| Failed | FAILED | 23 |
| Execution error | BROKEN | 2 |
| Skipped | SKIPPED | 4 |
| No final result | — | 78 |
| **Total** | | **522** |

The totals combine RC2 and RC3 and include failures recorded before fixes. Several failed variants can reflect the same defect. An execution error can also originate in the test itself. TestOps counts skipped checks separately from variants with no final result.

</details>

<details>
<summary>C. Release Changes and Verified Fixes</summary>

### Release Changes

| Change | Scope |
| --- | --- |
| FlipCTL main menu | Checked navigation and menu controls on the device and in the web interface. |
| Wi-Fi Scanner | Checked scan results, long SSIDs, list refresh and scanning while connected. |
| Status LEDs | Checked Ethernet and Wi-Fi separately and together, plus brightness settings. |
| KDE theme | Checked branding and verified that KDE did not repeatedly request missing assets. |
| MCU animations | Checked the main animation, CPU startup and the return to the main animation after Linux shutdown. |
| Stock profile names | Checked that renamed profiles booted and their names matched the profile catalog. |

### Verified Fixes

Some retests used separate component builds. Each result applies to the versions in its row.

| Issue | Retest result | Versions tested |
| --- | --- | --- |
| [#30 — App Manager offline message](https://github.com/flipperdevices/flipctl-slint/issues/30#issuecomment-7622020310) | A clear message is displayed. The catalog loads after connectivity is restored. | Linux/rootfs 1555, FlipCTL `dfb6094` |
| [#36 — Web panel misalignment on narrow screens](https://github.com/flipperdevices/flipctl-slint/issues/36#issuecomment-7622011471) | Element positions and control hit areas checked while changing window width. | Linux/rootfs 1555, FlipCTL `dfb6094` |
| [#39 — Missing RC channel in Reinstall](https://github.com/flipperdevices/flipctl-slint/issues/39#issuecomment-7622092976) | RC channel is available and version selection works. | Linux/rootfs 1555, FlipCTL `dfb6094` |
| [#31 — Incorrect MCU version](https://github.com/flipperdevices/flipper-linux-kernel/issues/31#issuecomment-7677752730) | Correct version display confirmed after the update. | RC3 |
| [Recovery #4 — USB gadget does not start automatically](https://github.com/flipperdevices/flipperos-recovery/issues/4#issuecomment-7625144263) | USB, Web, and API are available after a cold boot without manually starting the gadget. | Recovery `8a22d2f`, kernel `3f22a88c3dcc`, MCU `d3422c98` |
| [Recovery #5 — Kernel panic when booting a restored profile](https://github.com/flipperdevices/flipperos-recovery/issues/5#issuecomment-7625157778) | Three restored profile boots under Ethernet traffic completed without a panic. The control file was preserved. | Recovery `8a22d2f`, kernel `3f22a88c3dcc`, MCU `d3422c98` |

</details>

<details>
<summary>D. Core Functionality Tested</summary>

| Area | Scenarios tested |
| --- | --- |
| Boot and system controls | Stock profile startup, FlipCTL availability, active profile consistency with the catalog and root filesystem, device buttons and repeated Linux start and stop cycles |
| Desktop | Application launch, file operations, USB keyboard and mouse input, and One button controls |
| Storage | Reading and writing microSD cards and USB drives, renaming files, verifying checksums and reconnecting drives |
| USB | Drives, keyboards, mice and hubs over USB-A and USB-C |
| Video and audio | HDMI and USB-C DisplayPort output and reconnection, audio initialization and wired headset detection |
| Networking | Ethernet and Wi-Fi connectivity |
| Web FlipCTL | Connection, screen display, controls, App Manager and reconnection |
| Profile management | Creation, snapshots, renaming, restoration, deletion and rollback |
| Recovery | Web and API access, QA profile restoration and subsequent boot |

</details>

<details>
<summary>E. Known Issues and Limitations</summary>

The entries identify the affected build where recorded. Issues observed on RC2 may need confirmation on later builds.

### FlipCTL and Web

| Limitation | Issue |
| --- | --- |
| A static Wi-Fi IPv4 address cannot be configured through the FlipCTL UI | [#28](https://github.com/flipperdevices/flipctl-slint/issues/28) |
| The Power button and C shortcut in Web FlipCTL do not open the Power menu | [#37](https://github.com/flipperdevices/flipctl-slint/issues/37) |
| Unreliable input handling during signal loss and connection recovery. Observed again on RC3 #181, FlipCTL `dfb6094` | [#38](https://github.com/flipperdevices/flipctl-slint/issues/38) |
| SD Discard displays `no` when SD Status is unavailable | [#48](https://github.com/flipperdevices/flipctl-slint/issues/48) |
| Web Update offers an MCU firmware update when the latest RC version is already installed | [#49](https://github.com/flipperdevices/flipctl-slint/issues/49) |
| With 24 or more browser tabs, the active tab loses its selectable area | [#50](https://github.com/flipperdevices/flipctl-slint/issues/50) |

### Video, Audio, and Networking

| Limitation | Issue |
| --- | --- |
| No picture on Acer V277U with the automatically selected 2560×1440 @ 75 Hz / 10 bpc mode. | [#216](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/216) |
| The display loses input after switching to a mode with negative sync polarity | [#198](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/198) |
| Kodi shows a black screen after switching between USB-C DP and HDMI | [#193](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/193) |
| An MCU reset causes USB-C DisplayPort loss. Observed on RC2 | [#244](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/244) |
| HDMI audio and NAU8822 initialization. [Normal RC3 startup](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/139#issuecomment-7709731409) detected audio devices without an extra reboot. The issue remains open | [#139](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/139) |
| The initial headset jack state is not reported after Linux boot | [#211](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/211) |
| Wired headset autodetection limitations. Observed on RC2 | [#245](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/245) |
| Wi-Fi stops working after Airplane Mode is turned off | [#215](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/215) |

### MCU and System Components

| Limitation | Issue |
| --- | --- |
| MCU USB sometimes fails to enumerate after CPU shutdown | [#84](https://github.com/flipperdevices/flipperone-project/issues/84) |
| NVM uses only 512 KB of the 1004 KB Data partition | [#350](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/350) |
| GUI text can change between measurement and rendering | [#316](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/316) |
| The MCU recovery build is missing from full system update bundles | [#313](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/313) |
| GuiSrv crashes when executing `power reboot not halted` | [#307](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/307) |

### Power and Battery

| Known issue | Issue |
| --- | --- |
| Power Off and auto-off behavior while USB input power is connected | [MCU #340](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/340) |
| Stale battery and charging indication on the home screen | [MCU #355](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/355) |
| The PMIC keeps S0 rails powered during suspend-to-RAM | [Kernel #30](https://github.com/flipperdevices/flipper-linux-kernel/issues/30) |
| INA4230 reset failure during initialization | [Kernel #12](https://github.com/flipperdevices/flipper-linux-kernel/issues/12) |

### Build Infrastructure

| Limitation | Issue |
| --- | --- |
| Parallel kernel builds corrupt each other's output | [#79](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/79) |
| Risks associated with the shell form of ENTRYPOINT | [#78](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/78) |

</details>
