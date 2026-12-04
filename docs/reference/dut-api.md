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
| `dut.wifi.transfer_across_interruption` | Checksummed station transfers with the access point router before and after an AP-side outage, with link-down and rejoin observations |

## Fixtures

| Fixture | Provides |
| --- | --- |
| `suite` | Per-case access to the shared controller, retrying failed managed preparation |
| `dut` | Domain and platform adapters from that controller |
| `checkpoint` | Observation stage from the selected profile or `--fone-checkpoint` |
| `devices` | One cached Linux inventory per controller/checkpoint |
| `reporting` | Steps, selected attachments and secret registration |
| `wifi_ap` | Function-scoped temporary REST AP factory and cleanup |
| `wifi_peer` | REST station and payload exchange |
| `wifi_client` | Alias for `dut.wifi` |

Smoke preparation validates that one platform is selected and caches successful
readiness in the session controller. Failed preparation is retried by the next
case, within the explicit run budget. With `--fone-profile qualification`, `suite`
uses the qualification controller; its guard preserves phase order and acquires
the runtime actually needed by each case. Earlier testcase outcomes never gate
the next case.
Each controller exposes the shared DUT API. `wifi_ap` owns temporary router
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

A report is read as a scenario, so the steps of a case must describe it on
their own:

- Every test reports at least one step from its own body. A step reported by a
  fixture belongs to setup, and a cached fixture such as `devices` reports it
  for the first test of a checkpoint only.
- Every `assert` in a test body sits inside a step whose title states the
  expectation, for example `with reporting.step('Verify the RTC is within
  300 s of the system clock'):`. `require` and `require_i2c` from
  `tests/product/linux_assertions.py` report their inventory lookup as a step.
- Every public operation of a component reports a step. An operation that runs
  several commands names each of them with `with self.step('...'):`, so their
  command evidence is attached to the action it belongs to. Each command is a
  nested `Command <label>` step (`Start background command <label>` for a
  process left running) with the parameters `command`, `via`,
  `timeout_seconds` and `exit_code` (a background process has none when its
  step closes); its output stays in `<label>.log`, not in a report attachment. `command` is what runs by meaning, for example
  `dut_runner.py network-server --bind 192.0.2.10 --port 5207 --timeout 100`
  or `inventory.py` for an agent sent as `python3 -c` source. `via` lists the
  wrappers outermost first, for example `ssh user@192.0.2.10, sudo, env PATH,
  python3`, and is absent for a command run as it is. The `Ssh` transport
  names its hop and the fixed launch prefixes the package builds (`sudo -n`,
  `env`, `unshare --mount`, `timeout`, `systemd-run`, `python3`); code that
  wraps a command another way passes `shown=` and `via=` to `Ssh` or
  `Commands`, and `script=` names a `python3 -c` source. The full command
  line, options and paths included, is the first `COMMAND` line of the log.

`tests/framework/unit/test_architecture.py` checks these three rules.

Arguments are not captured automatically. A title may name the text or numeric
parameters it needs; default values are used when the caller omits them:

```python
@step('Switch the leased DUT runtime to {state} through fo-lab')
def switch_runtime(self, state):
    ...
```

A placeholder is a plain parameter name. Objects are refused, because their text
form may contain a credential; build such a title explicitly with
`reporting.step(f'...')` from the fields that are safe to show. Register
credentials before execution and attach only the observations needed to diagnose
the check. `attach_json`, `attach_text` and `attach(name, content, mime)` use the
shared sanitizer.

Application and profile-tool scenarios run as one helper on the DUT. The helper
records each action with its own `step('...')` and returns that journal as
`steps` in its reply. The operation shows the journal under its step with
`self.replay(result.get('steps'))`: every action appears with its outcome, and
the measured time of each action stays in the attached reply.

Pytest owns case timing and status. Measurements, controller phases and the final
qualification verdict are recorded as evidence and completion state. Keep cleanup
errors visible. Recorded provider outcomes describe what happened; resource
readiness must be established by operations, not inferred from another case's
pass/fail result.
