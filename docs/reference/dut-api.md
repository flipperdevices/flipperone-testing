# DUT API, Fixtures, and Report Steps

Tests use one DUT API over a fo-lab lease or an explicit local SSH connection.
Domain operations share the run context's transport and return structured
observations. Code ownership is defined in [project architecture](architecture.md).

## DUT API

| API | Responsibility |
| --- | --- |
| `dut.lab.ready`, `dut.lab.wait_usb` | Managed readiness and leased resource access |
| `dut.firmware` | Candidate installation/readback, MCU identity and embedded tests |
| `dut.linux.identity` | Linux runtime identity |
| `dut.hardware.snapshot` | Linux device inventory at a checkpoint |
| `dut.boot` | Planned Linux reboot, MCU desktop and uptime observations |
| `dut.power.status` | MCU battery and charger diagnostics |
| `dut.compute` | CPU/RAM workloads, kernel selftests and MCU heap observations |
| `dut.storage.integrity` | UFS file write and CRC32C readback |
| `dut.workloads` | Linux workload protocol, installation, baseline and health |
| `dut.ethernet.transfer` | Ethernet transfer in the requested direction |
| `dut.wifi.connect`, `dut.wifi.switch` | Wi-Fi connectivity observations |

## Fixtures

| Fixture | Provides |
| --- | --- |
| `suite` | Per-case access to the shared controller, retrying failed managed preparation |
| `dut` | Domain and platform adapters from that controller |
| `checkpoint` | Observation stage from the selected profile or `--fone-checkpoint` |
| `devices` | One cached Linux inventory per controller/checkpoint |
| `reporting` | Steps, selected attachments and secret registration |
| `wifi_aps` | Function-scoped exclusive AP controller and cleanup |
| `wifi_client` | Alias for `dut.wifi` |

Smoke preparation validates that one platform is selected and caches successful
readiness in the session controller. Failed preparation is retried by the next
case, within the explicit run budget. With `--fone-profile qualification`, `suite`
uses the qualification controller; its guard preserves phase order and acquires
the runtime actually needed by each case. Earlier testcase outcomes never gate
the next case.
Each controller exposes the shared DUT API. `wifi_aps` owns temporary router
resources; DUT connection cleanup belongs to the Wi-Fi client. fo-lab owns final
device baseline restoration for managed runs. Direct baseline access reads the
current runtime without installing or restoring an image.

## Report steps

Use `@allure.title` for a test name and `fone_metadata` for its classification.
Use steps for distinct operations inside the test, including shared assertion
helpers. The decorator lives in `fone_testing.runtime.steps`; it finds the reporting
facade in an explicit `reporting` argument or in `self.reporting`.

For example, the Linux identity test calls a shared helper from
`tests/product/firmware/assertions.py`:

```python
from fone_testing.runtime.steps import step


@step('Compare Linux build, kernel and profile with the expected runtime')
def assert_linux_identity(identity, expected, reporting):
    observed = identity.as_dict()
    reporting.attach_json('Linux identity comparison', {
        'expected': expected, 'observed': observed,
    })
    for name in ('BUILD_ID', 'kernel', 'profile'):
        assert observed[name] == expected[name]
```

The helper's call appears as a step under the current test, with the comparison
attached to it. A test can also group operations with
`with reporting.step('...'):`. Do not decorate an entire `test_*` method as one
outer step; the case already owns its name, timing and outcome.

Arguments are not captured automatically. Register credentials before execution
and attach only the observations needed to diagnose the check. `attach_json`,
`attach_text` and `attach(name, content, mime)` use the shared sanitizer.

Pytest owns case timing and status. Measurements, controller phases and the final
qualification verdict are recorded as evidence and completion state. Keep cleanup
errors visible. Recorded provider outcomes describe what happened; resource
readiness must be established by operations, not inferred from another case's
pass/fail result.
