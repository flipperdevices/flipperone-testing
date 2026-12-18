# Flipper One FlipperOS 0.2.0 — RC Test Report

Date: December 17, 2026  
Device: Flipper One f2  
Builds: RC2 #177 and RC3 #181  
Launch: [TestOps #64885](https://flipper.testops.cloud/launch/64885)  
Report status: Draft

| Component | [RC2 #177](https://github.com/flipperdevices/flipperone-update-bundles/blob/v0.2.0-rc2/bundle.yaml) | [RC3 #181](https://github.com/flipperdevices/flipperone-update-bundles/blob/v0.2.0-rc3/bundle.yaml) |
| --- | --- | --- |
| Hardware revision | `f2` | `f2` |
| MCU firmware | `0.2.0-rc2` (`51570a6c`) | `0.2.0-rc3` (`ed8ef07c`) |
| Linux kernel (mainline) | `7.4.0-rc5` (`3f22a88c3dcc`) | `7.4.0-rc6` (`dca9d97fa144`) |
| Linux build scripts | `50659fa7` | `8c0b63cf` |
| FlipCTL | `ada2dfaa` | `dfb60940` |
| Boot menu | `a08eb006` | `a08eb006` |
| Installer | `28857efa` | `a9e64a22` |
| Recovery | `c59cdbd6` | `331ab527` |

## 1. Test Results

Testing covered the main implemented release changes and basic Flipper One user scenarios. Retesting confirmed fixes to the FlipCTL interface, update channel selection, MCU version display, and Recovery behavior.

| Result | Number of test variants |
| --- | ---: |
| Passed — PASSED | 415 |
| Deviations recorded — FAILED | 23 |
| Execution ended with an error — BROKEN | 2 |
| Skipped — SKIPPED | 4 |
| No final result | 78 |
| **Total** | **522** |

**Power & Battery testing has been deferred by agreement to a separate test run after release.**

The Power & Battery area also has 48 PASSED and 1 SKIPPED result. These are included in the overall statistics; full power and battery qualification is conducted separately.

The statistics include manual and automated checks on RC2 and RC3. The FAILED count represents test variant results, not unique defects. Results recorded before fixes remain in the launch; confirmed fixes are listed in the retest section.

## 2. Scope and Approach

The checks provide a minimum assessment of implemented functionality: core user scenarios are supplemented with selected boundary values and edge cases.

The product map and test coverage are still being developed. The test suite is refined and expanded as implementation progresses and test evidence accumulates.

The findings apply to the stated builds, component versions, and tested hardware configurations.

## 3. Release Changes

| Change | Verification result |
| --- | --- |
| FlipCTL main menu | Core navigation and menu interaction scenarios checked in Device and Web |
| Wi-Fi Scanner | 20 variants passed: result display, long SSIDs, list refresh, and operation with an active network connection |
| Status LEDs | 15 variants passed: Ethernet and Wi-Fi states, concurrent operation, and brightness settings |
| KDE theme | Branding and absence of repeated polling for missing assets checked |
| MCU animations | Main animation, CPU startup, and return after Linux shutdown checked |
| Stock profile renaming | Booting profiles with their current names and consistency with the profile catalog checked |
| Release Candidate channel in Reinstall | Channel availability and version selection confirmed by retest |
| Web FlipCTL on narrow screens | Panel positioning and control hit area fix confirmed |
| MCU version display | Correct display confirmed after the RC update |
| Recovery | USB autostart and restored profile boot fixes confirmed |

## 4. Basic Functionality Tested

| Category | Tested scope |
| --- | --- |
| Boot and profiles | Stock profile boot, FlipCTL availability, and consistency of the running profile with the catalog and root filesystem |
| MCU controls | Buttons, main menus, animations, and repeated Linux start/stop cycles |
| Desktop | Application launch, file operations, USB keyboard and mouse input, and One button controls |
| Data storage | Reading and writing microSD cards and USB drives, file renaming, checksum verification, and reconnection |
| USB | Drives, keyboard, mouse, and hub operation through tested USB-A and USB-C connections |
| HDMI and DisplayPort | Video output and recovery after reconnection in tested configurations |
| Networking | Tested Ethernet and Wi-Fi scenarios, Wi-Fi Scanner, and network status indication |
| Web FlipCTL | Connection, screen display, core control actions, App Manager, and connection recovery |
| Profile management | Creation, snapshots, renaming, restoration, deletion, and tested rollback scenarios |
| Recovery | Web/API availability, QA profile restoration, and subsequent boot |

## 5. Confirmed Fixes

| Issue | Retest result | Version |
| --- | --- | --- |
| [#30 — App Manager offline message](https://github.com/flipperdevices/flipctl-slint/issues/30#issuecomment-7622020310) | A clear message is displayed; the catalog loads after connectivity is restored | Linux/rootfs 1555, FlipCTL `dfb6094` |
| [#36 — Web panel misalignment on narrow screens](https://github.com/flipperdevices/flipctl-slint/issues/36#issuecomment-7622011471) | Element positions and control hit areas checked while changing window width | Linux/rootfs 1555, FlipCTL `dfb6094` |
| [#39 — Missing RC channel in Reinstall](https://github.com/flipperdevices/flipctl-slint/issues/39#issuecomment-7622092976) | RC channel is available and version selection works | Linux/rootfs 1555, FlipCTL `dfb6094` |
| [#31 — Incorrect MCU version](https://github.com/flipperdevices/flipper-linux-kernel/issues/31#issuecomment-7677752730) | Correct version display confirmed after the update | RC3 |
| [Recovery #4 — USB gadget does not start automatically](https://github.com/flipperdevices/flipperos-recovery/issues/4#issuecomment-7625144263) | USB, Web, and API are available after a cold boot without manually starting the gadget | Recovery `8a22d2f`, kernel `3f22a88c3dcc`, MCU `d3422c98` |
| [Recovery #5 — Kernel panic when booting a restored profile](https://github.com/flipperdevices/flipperos-recovery/issues/5#issuecomment-7625157778) | Three restored profile boots under Ethernet traffic completed without a panic; the control file was preserved | Recovery `8a22d2f`, kernel `3f22a88c3dcc`, MCU `d3422c98` |

For [#139 — Audio initialization](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/139#issuecomment-7709731409), audio devices appeared after a normal RC3 startup without an additional manual reboot.

## 6. Known Issues and Limitations

### 6.1. FlipCTL and Web

| Limitation | Issue |
| --- | --- |
| A static Wi-Fi IPv4 address cannot be configured through the FlipCTL UI | [#28](https://github.com/flipperdevices/flipctl-slint/issues/28) |
| The Power button and C shortcut in Web FlipCTL do not open the Power menu | [#37](https://github.com/flipperdevices/flipctl-slint/issues/37) |
| Unreliable input handling during signal loss and connection recovery. Observed again on RC3 #181, FlipCTL `dfb6094` | [#38](https://github.com/flipperdevices/flipctl-slint/issues/38) |
| SD Discard displays `no` when SD Status is unavailable | [#48](https://github.com/flipperdevices/flipctl-slint/issues/48) |
| Web Update offers an MCU firmware update when the latest RC version is already installed | [#49](https://github.com/flipperdevices/flipctl-slint/issues/49) |
| With 24 or more browser tabs, the active tab loses its selectable area | [#50](https://github.com/flipperdevices/flipctl-slint/issues/50) |

### 6.2. Video, Audio, and Networking

| Limitation | Issue |
| --- | --- |
| No picture on Acer V277U with the automatically selected 2560×1440 @ 75 Hz / 10 bpc mode. Verified workaround: 1920×1080 @ 60 Hz | [#216](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/216) |
| The display loses input after switching to a mode with negative sync polarity | [#198](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/198) |
| Kodi shows a black screen after switching between USB-C DP and HDMI; a restart is required | [#193](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/193) |
| An MCU reset causes USB-C DisplayPort loss. Observed on RC2 | [#244](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/244) |
| HDMI audio and NAU8822 initialization. Normal startup on RC3 passed retesting; the issue remains open | [#139](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/139) |
| The initial headset jack state is not reported after Linux boot | [#211](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/211) |
| Wired headset autodetection limitations. Observed on RC2 | [#245](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/245) |
| Wi-Fi stops working after Airplane Mode is turned off | [#215](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/215) |

### 6.3. MCU and System Components

| Limitation | Issue |
| --- | --- |
| MCU USB sometimes fails to enumerate after CPU shutdown | [#84](https://github.com/flipperdevices/flipperone-project/issues/84) |
| NVM uses only 512 KB of the 1004 KB Data partition | [#350](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/350) |
| GUI text can change between measurement and rendering | [#316](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/316) |
| The MCU recovery build is missing from full system update bundles | [#313](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/313) |
| GuiSrv crashes when executing `power reboot not halted` | [#307](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/307) |

### 6.4. Build Infrastructure

| Limitation | Issue |
| --- | --- |
| Parallel kernel builds corrupt each other's output | [#79](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/79) |
| Risks associated with the shell form of ENTRYPOINT | [#78](https://github.com/flipperdevices/flipperone-linux-build-scripts/issues/78) |

## 7. Power and Battery — Agreed Deferral

Extended checks of charging, discharging, power bank operation, and related power transitions have been deferred by agreement to a separate run after release, as implementation is still being refined.

Full power and battery qualification is outside the scope of this report.

| Known issue | Issue |
| --- | --- |
| Power Off and auto-off behavior while USB input power is connected | [MCU #340](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/340) |
| Stale battery and charging indication on the home screen | [MCU #355](https://github.com/flipperdevices/flipperone-mcu-firmware/issues/355) |
| The PMIC keeps S0 rails powered during suspend-to-RAM | [Kernel #30](https://github.com/flipperdevices/flipper-linux-kernel/issues/30) |
| INA4230 reset failure during initialization | [Kernel #12](https://github.com/flipperdevices/flipper-linux-kernel/issues/12) |
