# DUT API, Fixtures, and Report Steps

Tests use one DUT API over a fo-lab lease or an explicit local SSH connection.
Clients receive typed connection resources and explicit dependencies, and return structured
observations. Code ownership is defined in [project architecture](architecture.md).

Public types are imported from `fone_testing.sdk`. For example:

```python
from fone_testing.sdk import Dut, Lab


def test_desktop(dut: Dut, lab: Lab, reporting):
    lab.switch_runtime('linux')
    reply = dut.flipctl.ping()
    with reporting.step('Verify the desktop answered the IPC ping'):
        assert reply.reply == 'ok flipctl'
```

## DUT API

| API | Responsibility |
| --- | --- |
| `lab.ready`, `lab.wait_usb`, `lab.switch_runtime` | Managed readiness and leased resource access |
| `dut.mcu` | Typed MCU identity, heap, threads, uptime, desktop, power, diagnostics and unit-test observations |
| `dut.linux.identity` | Linux runtime identity |
| `dut.linux.shell` | Current SSH transport for explicit commands |
| `dut.flipctl.ping`, `dut.flipctl.frame` | Desktop IPC reply and typed panel-region observations |
| `dut.flipctl.installed_apps`, `install_app`, `run_app`, `remove_app`, `press_key` | App manager and input protocol operations |
| `dut.linux.helpers.run` | Upload, bounded execution, observations and cleanup for a test-owned Python helper |
| `dut.linux.hardware.snapshot` | Linux device inventory at a checkpoint |
| `dut.linux.request_reboot` | Request a reboot; test-owned helpers wait for and verify a new boot |
| `dut.mcu.power_status` | MCU battery and charger diagnostics |
| `dut.linux.workloads.cpu`, `memory`, `selftest` | Bounded Linux tool invocation and raw result replies |
| `dut.linux.storage.integrity` | UFS file write and CRC32C readback |
| `dut.linux.workloads` | Linux workload protocol, installation, baseline and health |
| `dut.linux.ethernet.transfer` | Ethernet transfer in the requested direction |
| `dut.linux.wifi.connect`, `dut.linux.wifi.switch` | Wi-Fi helper replies, connection observations and exit codes |
| `dut.linux.wifi.hold` | A connection context; its session exposes `initial`, `wait_down()`, `wait_up()` and `exchange(router)` |
| `dut.linux.profiles.snapshot` | Mounted root, product profile catalog and boot entries |
| `dut.linux.kodi.rpc` | Kodi JSON-RPC |
| `lab.hdmi_analyzer` | Context manager for raw observations from the leased HDMI analyzer |
| `lab.console_evidence` | Collect leased console events and scrubbed transcripts without choosing a product verdict |

Clients return measured results even when a verifier reports a product failure.
For example, `dut.linux.workloads.cpu` returns the workload reply with `exit_code`, and
`dut.linux.ethernet.transfer(direction, seconds=seconds, streams=streams)` returns
`measurements`, `exit_code` and
`server_exit_code`. The calling product test asserts successful completion and
its expected measurements. Malformed replies, connection failures, unsafe
resource use and cleanup errors still raise operation errors.

Tests pass CPU/RAM durations, memory size/iterations, UFS size/budget and Ethernet
duration/stream count explicitly. The selected qualification settings live in
`tests/linux/workloads/workload_parameters.py`, which is also shipped beside the standalone
workload program. Decoders return valid empty observations; product tests decide
which applications, threads and profiles must be present.

## Fixtures

| Fixture | Provides |
| --- | --- |
| `suite` | Per-case access to the shared controller, retrying failed managed preparation |
| `dut` | MCU, Linux and Flipctl clients from that controller |
| `lab` | Leased bench controls, console and attached equipment |
| `environment` | Typed connection state and command evidence, without run arguments or candidate expectations |
| `after_teardown` | Explicitly register a final-evidence assertion after the current case's fixture finalizers |
| `checkpoint` | Observation stage from the selected profile or `--fone-checkpoint` |
| `devices` | One cached Linux inventory per controller/checkpoint |
| `reporting` | Steps, selected attachments and secret registration |
| `wifi_ap` | Function-scoped temporary REST AP factory and cleanup |
| `wifi_peer` | REST station and payload exchange |
| `wifi_client` | Alias for `dut.linux.wifi` |
| `expected_mcu_identity`, `prepared_mcu_uid` | Selected firmware properties and the prepared DUT's hardware UID |
| `mcu_runtime_mode` | Expected desktop mode from the profile selection or `--mcu-state` |
| `record_mcu_uptime` | Explicit baseline capture for the current continuity interval |
| `mcu_observations` | Recorded standalone, Linux-online and smoke samples |
| `begin_mcu_observations` | Explicitly open the smoke interval before the case's MCU actions |
| `mcu_log_evidence` | One optional MCU log attempt per checkpoint |
| `candidate_preparation` | Explicit selected-image installation and preparation receipts |
| `verified_candidate_pair` | Product-owned assertions for the current Linux and MCU before mutations |
| `verify_selected_candidate` | Explicit current-image check when a qualification candidate is selected |
| `workload_observations` | Facts recorded by the explicit preparation, UFS write and reboot cases |
| `retained_ufs_storage` | UFS reference lifetime across cases, with cleanup before controller finalization |
| `workload_baseline`, `ufs_write`, `planned_reboot` | Read earlier observations without running the producing actions |
| `profile_session` | An owned clone with explicit operations and restoration |
| `user_update_session` | An owned update root, authenticated handovers, tracked writers and restoration |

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
`tests/linux/firmware/assertions.py`:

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
  `tests/linux/assertions.py` report their inventory lookup as a step.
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

Atomic application and profile-tool scenarios are test-owned `agent.py` files
under `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e`, executed through `dut.linux.helpers.run`. The helper
records each action with its own `step('...')` and returns that journal as
`steps` in its reply. Each row records a monotonic `offset_seconds` and duration
in `seconds`. The Linux helper client records the invocation's host interval in
`host_timing`. The test result helper renders the journal with:

```python
replay_journal(reporting, reply.get('steps'), execution=reply.get('host_timing'))
```

Allure steps retain their outcomes and measured durations. Their timestamps are
aligned to the host invocation, without relying on the DUT wall clock or waiting
during replay. Invalid or out-of-window timing uses ordinary step reporting;
the raw reply remains available for diagnosis. Pytest's case timing and verdict
are unchanged.

Pytest owns case timing and status. Measurements, controller phases and the final
qualification verdict are recorded as evidence and completion state. Keep cleanup
errors visible. Recorded provider outcomes describe what happened; resource
readiness must be established by operations, not inferred from another case's
pass/fail result.
