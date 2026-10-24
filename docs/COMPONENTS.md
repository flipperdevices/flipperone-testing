# Product components and report steps

All Linux, MCU, Wi-Fi and integration cases use the same three layers:

| Layer | Responsibility | Entry point |
| --- | --- | --- |
| Tests / shared checks | Scenario, expected values and assertions | `tests/{linux,mcu,wifi,integration}`, `system_tests/checks` |
| Product components | Named operations, parsing, structured observations and selected evidence | `dut` fixture and `system_tests/components`, `dut.wifi`, `wifi_aps` |
| Transports | Command execution, SSH framing, file transfers, process cleanup, bounded timeouts and sanitized diagnostics | `system_tests/transport.py`; the restricted MikroTik RPC transport |

`dut` composes components over the **existing** suite's prepared lease. It does
not acquire another device. `Suite` owns candidate metadata, ordered phases,
the overall deadline and unconditional evidence collection. Managed installation
and readiness still call fo-lab; MCU CLI access uses the leased `fo uart` proxy.

## Component API

| Component | Operations |
| --- | --- |
| `dut.lab` | `ready`, `install_candidate`, `verify_mcu_installation`, `wait_usb` |
| `dut.linux` | `identity`, `reboot`; identity returns `LinuxIdentity` |
| `dut.hardware` | `snapshot(checkpoint)`; shared fixture caches it once per checkpoint |
| `dut.mcu` | `identity`, `heap`, `power`, `desktop`, `uptime`, `unit_tests` |
| `dut.workloads` | `validate_bundle`, `install`, `baseline`, `cpu`, `memory`, `storage`, `selftest`, `health` |
| `dut.ethernet` | `transfer(direction)` |
| `dut.wifi` | `connect(ap)`, `switch(*aps)`; returns `WifiConnection` observations |
| `wifi_aps` | Owned temporary AP creation, changes, removal and lease cleanup; see [WIFI.md](WIFI.md) |

```python
from reporting.steps import step
from system_tests.checks.wifi import assert_wifi_connection


@step('Verify connectivity to the requested Wi-Fi network')
def test_connection(dut, wifi_aps, reporting):
    ap = wifi_aps.create('Example', band='2ghz', security='open')
    connection = dut.wifi.connect(ap)
    assert_wifi_connection(connection, ap, wifi_aps.info['subnet'], reporting)
```

Tests call component methods and consume observations, rather than constructing
SSH commands or interpreting CLI text. Shared parsers enforce complete/valid
responses and embedded workload verification. Selected firmware identities,
driver/node expectations, Wi-Fi identity/addressing and continuity expectations
are expressed by the cases and shared assertion helpers.

## Semantic report steps

`@step('Human-readable operation')` wraps the existing `reporting.step` facade.
Component methods obtain it from their execution context. Test functions and
shared assertion helpers explicitly request the `reporting` fixture. The
decorator preserves function metadata/signatures, pytest parametrization and
the original Allure full names/history identities.

Each case has an intent step, with component operations and checks nested
under it. For example:

```text
Verify reconnection after Wi-Fi SSID and password rotation
  Create a temporary Wi-Fi access point
  Connect to the requested Wi-Fi network and measure connectivity
    Renew the bounded Wi-Fi AP lease
    Verify reported restoration of the DUT Wi-Fi settings
  Verify Wi-Fi identity, addressing, gateway traffic and management route
  Reconfigure an owned Wi-Fi access point
  Connect to the requested Wi-Fi network and measure connectivity
  Verify Wi-Fi identity, addressing, gateway traffic and management route
Fixture teardown
  Restore the router by releasing owned test access points
```

Every step has the native Allure status and timing. Expected/observed device
facts, parsed MCU readings, workload results, Ethernet measurements and Wi-Fi
restoration are attached at the operation that produced or checked them.
Technical command metadata is a diagnostic attachment inside the semantic step.
Expected connection failures during reboot polling stay inside the wait
operation; they do not become failed child steps in an otherwise successful case.

The decorator never captures arguments automatically. Register credentials
before execution and attach explicit safe fields through `reporting.attach_json`
or component `attach`. AP handles exclude their controller from dataclass
serialization and their password from representations. Wi-Fi credentials travel
over stdin; report comparisons contain public AP settings and observations.

## Adding or changing an operation

Implement the command and response parser in the appropriate component, using
the shared transport. Give the public operation a semantic step and return
structured observations. Put the expected behavior in a test/shared assertion
helper, attach the relevant expected/observed values, and keep cleanup bounded
and visible. The `wifi_aps` fixture retains its independent router watchdog.

Default pytest remains hardware-free. Native contract tests execute all 101
integration cases, all smoke modes and failure/cleanup paths with synthetic
backends. They check step nesting, statuses, evidence redaction and history
identities. Component tests cover actual command quoting, typed observations,
the workload upload and entry-point execution. Hardware qualification must also
check the generated native steps and the published Allure report.

## Qualification record — 2026-10-24

Implementation: `08693ab6d8a4f6bc640b076faab388bab458fd32` on
`ssecsd/test-steps`.

- Offline suite: **262 passed, 147 subtests passed**. Synthetic native runs
  exercise all 101 integration cases and the Linux/MCU/Wi-Fi smoke modes,
  including failure, interruption, cleanup and skipped-phase paths. Every
  successful product case has semantic steps. Collection remains 101 integration,
  22 Linux, 6 MCU and 8 Wi-Fi cases; the MCU suite runs in each requested mode.
- Hardware workflow
  [40138663342](https://github.com/flipperdevices/fo-system-testing/actions/runs/40138663342)
  attempt 1 stopped before product tests after three GitHub kernel-source fetch
  timeouts. Attempt 2 fetched and built the tools, installed and verified the
  selected Linux/MCU candidate, then stopped at the existing MCU power assertion:
  **5 passed, 1 failed, 95 skipped**.
- The failing MCU command reported `BAT.voltage: -0 mV`; the same value is
  present in the independent MCU UART capture. The selected MCU image is
  `b73307d`, SHA-256
  `6905bab159049c051a5eed90baabe2d66f4e4f6007d4299c9bd995d07f078fe5`,
  identical to the preceding successful main nightly
  [40130661671](https://github.com/flipperdevices/fo-system-testing/actions/runs/40130661671),
  which observed 8579 mV. Command framing and the power parser are unchanged.
  The failure is preserved; no retry or relaxed voltage assertion was added.
- Comparing native results with that main run confirmed all **101 history
  identities and case keys unchanged**, including the cases skipped by the
  phase guard. All six executed cases have an intent step and a nested component
  step; both levels correctly fail for the power assertion.
- The published [Allure HTML report](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/flipperone-system-tests/allure/nightly-linux/40138663342/2/index.html#888c3168722c204c01bc7dc77980e46b)
  was inspected in a browser: semantic steps, native timing/status and the MCU
  response attachment are visible. Rerunning the same workflow also exposed an
  existing TestOps metric-attachment conflict (`Attachment content mismatch`);
  native results and the HTML report were still published.
- This is **not a successful full hardware qualification of the refactor**:
  the remaining Linux, workload, Ethernet, Wi-Fi and reboot cases did not execute
  after the power failure. Their hardware qualification remains outstanding.
  The earlier successful main run qualifies the preceding implementation only.
- At **22:56:47 UTC**, `fone01` returned to **FREE** with no jobs or queued
  leases. Fresh probe/UART/SSH/USB/baseline checks passed: Linux build 1178
  Desktop, kernel `7.3.0-rc2-g28eede17bed1`, MCU `93d73772`, target 2, clean
  commit. Read-only router inspection found zero test APs, bridge ports and
  DHCP leases, and an empty lease owner. No router configuration was changed.
