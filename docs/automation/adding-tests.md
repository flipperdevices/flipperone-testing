# Add or Change a Product Test

## Write the check

Find the capability under `tests/product` and keep the scenario and expected
results there. Prefer extending its existing test class: shared platform and
report metadata already live on the module or class. A method needs a readable
`allure.title`; use `pytest.mark.parametrize` for variants of the same behavior.

Use the existing `dut` operations for device access. Keep the expected behavior
visible in assertions and name the actions and checks with report steps. For
example, the MCU power check in `tests/product/system/test_mcu_runtime.py` uses
the board's existing limits:

```python
from fone_testing.platforms.mcu.power_response import measured


@allure.title('Verify MCU battery and charger readings are within limits')
def test_power_readings_within_limits(self, reporting, dut, checkpoint):
    value = dut.mcu.power_status(checkpoint=checkpoint)
    for name, (low, high) in {'BAT.voltage': BATTERY_MV, 'BAT.NTC': BATTERY_C,
                              'charger.temperature': CHARGER_C}.items():
        with reporting.step(f'Verify {name} is within {low}..{high}'):
            reading = measured(value, name)
            assert reading is not None, f'{name} not reported by the MCU'
            assert low <= reading <= high, f'{name} {reading} outside {low}..{high}'
```

The parser decodes units; the test imports its limits from
`tests/product/board_expectations.py`. Reuse an existing helper when it fits;
add shared device operations under `src/fone_testing` when another scenario
needs them. See the [DUT API](../reference/dut-api.md) and
[metadata reference](../reference/pytest-metadata.md) for a new capability.

Clients perform requested operations, return observations and process exit codes,
and clean up the resources they own. The product test decides whether those
observations meet its expectations. Keep scenario order, expected values and
assertions under `tests/product`; a workload reporting a failed verification is
an observation for the test to assert. Transport failures, malformed replies,
resource ownership and cleanup errors remain client responsibilities.

When a sequence must run atomically on the DUT (for example inside a private
mount namespace), keep its standalone `agent.py` beside the product tests.
`dut.linux.helpers.run` uploads and executes that source, returns its reply and exit
code and removes the helper. `assert_helper_completed` renders the action journal
and verifies the reply in the product test. The test owns the
request, execution budget and acceptance assertions. Do not add a scenario
registry to the framework package.

Keep the action sequence in the test body. Use fixtures to acquire resources and
release them, and small assertion helpers for repeated comparisons. For example,
Wi-Fi tests use `with dut.linux.wifi.hold(ap, payload=True) as station`, inspect
`station.initial`, call `station.exchange(peer)` and assert its reply before
disturbing the AP. The session owns paths, polling budgets and restoration;
the test chooses the disturbance and when to exchange again.

For workload and recovery checks, reuse the named fixtures in
`tests/workload_fixtures.py`. The workload settings are declared once in
`tests/product/workload_parameters.py`; use them for the explicit SDK arguments.
Workload preparation delivers that module beside `workload_agent.py`, and the
qualification configuration supplies the same settings to the run summary.
The framework has no default product workload preset.

These fixtures expose recorded facts without running
workloads or rebooting. `tests/support/test_workloads.py` explicitly installs tools
and captures the baseline. The UFS write test performs and records the original
write; the reboot test requests and records the reboot. `ufs_write` and
`planned_reboot` let later checks inspect those original observations. When running
a consumer separately, include the preparation and producing cases in order;
missing evidence fails visibly and never triggers a replacement write or reboot.
The UFS producer acquires `retained_ufs_storage`, whose session finalizer releases
the reference before controller collection. The persistence case also releases
it after its read. The runner does not select or clean up scenario resources.

Call `verify_selected_candidate()` explicitly before a feature scenario that
mutates the selected qualification image. It checks the current Linux/MCU pair
when running a qualification; smoke uses its prepared runtime. The guard is not
inferred from phase names.

Use the typed `Dut` and `Lab` from `fone_testing.sdk` in test signatures.
MCU commands belong to `dut.mcu`, Linux operations to `dut.linux`, and desktop
IPC, frame, app manager and input operations to `dut.flipctl`. Acquire bench
controls through `lab`, and raw connection resources through `environment`.

Application fixtures select their `agent.py` and pass requests to `dut.linux.helpers`.
Standalone SDK modules live in `platforms/linux/remote` and use only the Python
standard library. Locate their source with `LINUX_REMOTE_ROOT` from
`fone_testing.runtime.paths`. If an atomic scenario needs one, pass its path in
`support_files`; the helper runner uploads these files into one private directory
and removes that directory afterwards.
Profile probes reuse `platforms/linux/remote/profiles.py` for device IO; Kodi playback
reuses `platforms/linux/remote/kodi_rpc.py`. Keep scenario actions beside the test and ship
the required SDK files explicitly rather than copying their implementation.
Profile fixtures in `tests/product/profiles/conftest.py` select expected profiles
and source/target builds; test modules contain the actions and assertions. Use
`profile_session(...)` or `user_update_session(...)` as a context manager
so cleanup runs after a failed assertion. For HDMI checks, use `lab.hdmi_analyzer()` and
pass the local clip to `profile.create(media_clip=clip)`; the profile client owns
its upload path and removal.

MCU tests use `expected_mcu_identity`, `prepared_mcu_uid` and `mcu_runtime_mode`
for their expectations. `record_mcu_uptime()` belongs in the interval's explicit
preparation step. Smoke tests call `begin_mcu_observations()` before their MCU
actions; the continuity check reads that interval from `mcu_observations` after
this call and compares it with a fresh uptime. Keep the sample across Linux reboots and
never capture a replacement baseline to make a continuity check run. Standalone
and Linux-online intervals are kept separately in `tests/mcu_fixtures.py`.

## Include it in a run

Edit `tests/profiles/qualification.py` when the test needs a new selection or
checkpoint. A selection of a file or class already includes new methods and
parameter variants within it.

Set the required runtime on the selection:

| `runtime` | Readiness |
| --- | --- |
| `'linux'` | Linux and SSH |
| `'mcu'` | MCU console access; CPU power is left to the test's own observations |
| `'mcu-standalone'` | Verified CPU-off MCU mode |
| `None` | Host-only work, preparation, or a check that performs its own transition |

For example, MCU power readings belong to `MCU_POWER` in the standalone checkpoint: Linux must
be stopped while the MCU owns the shared power bus. Keep temporary state and
cleanup in the owning fixture or operation.

Use `Selection.minimum_remaining_seconds` for a qualification admission budget.
The executor checks it after fixture setup and before the test body; workload
duration stays a parameter of the product test.

Set `Selection.stop_on_failure=True` for preparation whose failure must stop the
run. Declare permitted resource absences with `optional_resources=('resource name',)`;
the test reports them with `UnavailableResource(name, reason)`. A skip during
setup or a subsequent cleanup failure does not count as successful completion.
These rules belong to the selection, independent of phase and testcase names.

Use `pytest.mark.fone_requires_option('--option-name')` when a smoke case needs an
explicit CLI input. Qualification can resolve the input from its selected image.

For kernel selftests, edit `tests/product/compute/selftests.json`. Each entry names
a `binary` as `group/name`; use `sources` for a binary that must be linked from
specific upstream C files instead of its Makefile. The product parametrization
and builder read this description. The DUT runner reads the resulting tool
manifest. Adding a normal selftest requires no copied lists or report changes.

Collection resolves the selections into concrete pytest node IDs, including
parameters and checkpoints. New methods and variants within a selected file or
class become part of its plan automatically.

## Check the selection locally

From the configured Python environment at the repository root:

```sh
python3 -m pytest --collect-only -q tests/product/system/test_mcu_runtime.py
python3 -m pytest --collect-only -q -c pyproject.toml . --fone-profile qualification-mcu
```

Use the changed file and the relevant profile. Collection requires no DUT.
A new file or class must be selected by the full qualification plan; an invalid
selector or missing product case fails collection. Run the affected framework
checks when changing shared execution, transport, or parsing behavior.

## Run and inspect

Choose the managed workflow for the capability and select the branch containing
the change; see [execution profiles](runs.md). Run inside a fo-lab lease for
hardware checks.

Open the published Allure report, find the case by its title, and inspect its
steps and attachments. Qualification artifacts include `native-checks.json`:
`plan` lists every required node ID by phase, while `checks` records actual
execution. An incomplete qualification also lists its unfinished node IDs in
the `native-coverage` entry of `summary.json`.

The mandatory plan is recorded before pytest and TestOps filters. Filtering a
case does not turn a partial qualification into a complete one.
