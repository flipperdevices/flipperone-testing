# Product suite boundaries

All suites use the official `allure-pytest` adapter and the same `reporting.run`
and final Allure action. Tests, evidence collection, publication and lab baseline
restoration remain separate outcomes. The combined nightly runs daily at 03:00 UTC.

| Suite | Cases | Preparation | Hardware workflow |
| --- | --- | --- | --- |
| Linux | 22 | State-only `linux` | `test-linux.yml` |
| Wi-Fi | 8 | State-only `linux`, restricted AP controller | `test-linux.yml`, `suite=wifi` |
| MCU | 6 per mode | State-only `mcu` or `mcu-standalone` | `test-mcu.yml` |
| Integration | 101 | Select and install a coherent Linux + MCU bundle | `test-integration.yml` → `nightly-linux.yml` |

## Shared code

- `system_tests/checks/linux.py`: the same 21 device assertions at Linux smoke and
  all three integration checkpoints. `linux_inventory.py` is uploaded to the DUT.
- `system_tests/checks/mcu.py`: shared heap, power and desktop checks. Existing
  strict CLI parsers and embedded-suite checks remain in `nightly/mcu.py`.
- `system_tests/checks/wifi.py`: the same eight connectivity scenarios in the
  focused Wi-Fi suite and the mandatory nightly Wi-Fi phase.
- `system_tests/fixtures.py`: preparation for explicit smoke components and an
  inventory cache keyed by controller and checkpoint, also used by integration.
- `system_tests/prepared.py`: a state-only adapter using the existing bounded
  runtime context and the shared `dut` components.
- `system_tests/dut.py`, `components/`, `transport.py`: the common component and
  transport APIs for every product suite; see [COMPONENTS.md](COMPONENTS.md).
- `tests/integration/conftest.py`: integration's ordered phase controller,
  deadline, failure propagation, unconditional evidence collection and exact
  mandatory case counts. Selecting a subset cannot pass qualification.
- `system_tests/wifi/`: temporary AP controller, router watchdog and DUT Wi-Fi
  client, exposed by `wifi_aps` / `dut.wifi`; see [WIFI.md](WIFI.md).

Smoke suites consume `fo state` readiness and then check the reported runtime.
They do not re-test the lab's resource grants, cleanup or programmers. Expected
versions and MCU UID come from the preparation snapshot. There are no stand
firmware hashes, build numbers or hardware UIDs hardcoded into product tests.
Smoke does not select a candidate or install a component with a pinned
counterpart. That is still the responsibility of the integration bundle workflow.

Linux smoke checks BUILD_ID/kernel/profile over SSH and all existing device
initialization assertions. MCU smoke checks clean target-2 identity and UID,
heap accounting, finite power readings, desktop state, the atomic embedded
`unit_tests` command and uptime continuity. `mcu` leaves CPU power unchanged, so
its desktop may have a CPU app or no app; `mcu-standalone` requires no running app.
Readiness of the requested mode remains fo-lab's contract. These checks do not
claim physical I/O validation.

## Explicit local entry points

Default local testing is safe for a development checkout:

```sh
python3 -m pytest
python3 -m pytest --collect-only tests/linux tests/mcu tests/wifi tests/integration
```

Actual product execution requires an existing fo-lab lease and the appropriate
UART/USB/network resources. Run one smoke component per job, with a fresh output
directory; its fixtures call `fo state` exactly once:

```sh
python3 -m reporting.run --suite linux-smoke --results test-results/linux \
  -- tests/linux --system-output test-results/linux -v

python3 -m reporting.run --suite mcu-smoke-mcu --results test-results/mcu \
  -- tests/mcu --system-output test-results/mcu --mcu-state mcu -v

python3 -m reporting.run --suite mcu-smoke-mcu-standalone --results test-results/standalone \
  -- tests/mcu --system-output test-results/standalone --mcu-state mcu-standalone -v
```

The workflows use the shared fo-lab `fo-test:runtime` image, which supplies the SSH client/sshpass used by
the shared controller. CI adds `--no-html` and runs the final Allure action with
`if: always()` in the same hardware job. Native outcomes and sanitized diagnostics
are preserved when checks fail. Raw readiness credentials are not uploaded.

## Integration compatibility

`nightly/run.py` now selects `tests/integration/test_nightly.py`. Its original
CLI flags, selected bundle, original 93 assertions, workloads, deadlines,
single lease, console-fault gates, completion checks and `nightly-linux` reporting
identity are retained. The workflow file and its concurrency group are unchanged.
Both direct `nightly-linux.yml` dispatch and `test-linux.yml` with `suite=nightly`
remain available; `test-integration.yml` is an additional named entry point.
Eight mandatory Wi-Fi checks add a `wifi-connectivity` phase after Ethernet;
the exact completion counts include all 101 checks. Their restricted router
identity must be provisioned before running the updated nightly.

The reporting sanitizer maps moved integration and Linux device test names to
their previous canonical names before calculating history IDs. Existing callers
keep their history scope. The new integration workflow has its own GitHub workflow
history scope, as any new caller does. The two MCU smoke modes are deliberately
reported separately.
