# Execution Profiles

Product tests live under `tests/product`, grouped by capability.
Profiles select tests and define device preparation.
[Pytest metadata](../reference/pytest-metadata.md) classifies results separately.

| Profile | Purpose | Preparation | Entry point |
| --- | --- | --- | --- |
| Linux smoke | Check Linux runtime readiness | State-only `linux` | `test-linux.yml`, `suite=smoke` |
| Wi-Fi | Check connectivity using controlled access points | State-only `linux` and temporary AP controller | `test-linux.yml`, `suite=wifi` |
| MCU smoke | Check MCU runtime in the selected mode | State-only `mcu` or `mcu-standalone` | `test-mcu.yml` |
| Device baseline | Observe the current device runtime | Existing Linux runtime, associated Wi-Fi, USB to the test host | Local execution |
| Linux + MCU qualification | Assess a selected candidate through a managed profile | Install the selected Linux + MCU bundle | `nightly-linux.yml` or `test-integration.yml` |

## Inspect selected tests

Use collection from the checked-out revision to inspect test selection:

~~~sh
python3 -m pytest --collect-only -q tests/product
python3 -m pytest --collect-only -q tests/product -m device_baseline
python3 -m pytest --collect-only -q tests/product -m linux_smoke
python3 -m pytest --collect-only -q -c pyproject.toml . --fone-profile qualification
~~~

Collection resolves selectors and parametrization without preparing a DUT.
Use the selector from another execution command to inspect that set.
The [qualification descriptor](../../tests/profiles/qualification.py)
defines ordered selections, checkpoints, and declared resource relationships.
Earlier testcase outcomes never determine whether another testcase runs.
Module markers and parametrization define independent product selections.

Collection shows planned execution. Run results show what actually executed,
including skips, failures, parameters, and checkpoints.
Repeated checkpoints count as executions of the same case.
Use [identity rules](../reference/result-contract.md#identity-and-history)
when comparing case history.

To attempt every product execution variant, run qualification, `suite=features`
in `test-linux.yml`, and its `suite=baseline` selection. The latter selects
`device_baseline and not linux_smoke`: the baseline-only RAM, Wi-Fi, battery,
service-manager and host/DUT USB identity checks. It uses a managed Linux lease
and reports separately as `baseline-complement`. An existing Wi-Fi association
is an explicit prerequisite of the read-only Wi-Fi baseline check.

## Framework tests

~~~sh
python3 -m pytest
python3 -m pytest tests/framework/unit
python3 -m pytest tests/framework/integration
~~~

Default execution selects `tests/framework` and uses fake devices.
It requires no hardware. Product collection does not prepare a DUT.

## Linux inventory

Linux smoke, the local device baseline, and qualification share initialization
checks. Qualification repeats the selected inventory checks before workloads,
after workloads, and after the planned reboot.

Board-specific checks use the
[F0B1C2 engineering board contract](../../tests/product/board_expectations.py)
for the lab device with 8 GiB RAM. Those checks fail if Linux reports a different
board model. The inventory checks cover power ICs and rail monitors on I2C,
on-board USB link speeds and Type-C ports, MCU functions, CPU topology and
frequency limits, installed RAM, thermal readings, UFS readiness and health,
and RTC readiness and agreement with the system clock.
For the MCU power, regulator, and thermal functions, the checks verify
registration without requiring Linux drivers.

Inventory checks assess software-visible readiness. Computation and memory
integrity are checked separately in the [workload profile](#workload-profile).

## Local device baseline

`device_baseline` observes software-visible state on the current Linux image.
Direct mode reads that state without installing firmware, rebooting,
running stress workloads, or changing network profiles.
Selected test assertions define the verified scope; use collection and run results
to determine which observations were made.

Keep Wi-Fi associated and USB connected to the computer running pytest.
See [device access requirements](setup.md#device-access) for host and DUT dependencies.

Replace `DUT_HOST` with the device address.
`--dut-host` selects direct SSH instead of a fo-lab lease.
`--dut-user` defaults to `user`; `--dut-port` defaults to 22.
Use `--dut-identity` for an OpenSSH key.
For password authentication, set `FONE_DUT_PASSWORD`.
Windows pins the observed SSH host key before login and uses a temporary password
file outside evidence, removed during teardown.

Windows PowerShell, after installing the [report runtime](reports.md#local-execution):

~~~powershell
$env:FONE_DUT_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'DUT password' -AsSecureString)).Password
try {
    python -m fone_testing.reporting.allure.run --suite device-baseline --results test-results/device-baseline --full-profile -- tests/product -m device_baseline --dut-host DUT_HOST --dut-user user --system-output test-results/device-baseline -v
} finally {
    Remove-Item Env:FONE_DUT_PASSWORD
}
~~~

With SSH key authentication:

~~~sh
python3 -m fone_testing.reporting.allure.run --suite device-baseline \
  --results test-results/device-baseline --full-profile -- tests/product \
  -m device_baseline --dut-host DUT_HOST --dut-user user \
  --system-output test-results/device-baseline -v
~~~

Use a fresh results directory. Direct mode accepts only baseline checks.
The first observed build/kernel/profile becomes the run's identity baseline;
later observations check continuity against it.
Assess results against the [testing plan](../strategy/baseline.md).

## Smoke execution

Run inside an existing fo-lab lease, with one smoke platform per invocation
and a fresh results directory.
Linux smoke prepares state once and shares inventory within each checkpoint.
Only successful preparation is shared: a failed state acquisition fails the
current case, and the next case retries within the run budget. Firmware identity
and MCU uptime are assessed by their own cases; they do not block unrelated
capabilities through a shared setup failure.
An SSH transport loss invalidates successful managed preparation and cached
inventory; the next case reloads readiness and its current lease address.
MCU mode leaves CPU power unchanged; standalone mode requires no running CPU app.

~~~sh
python3 -m fone_testing.reporting.allure.run --suite linux-smoke \
  --results test-results/linux -- tests/product -m linux_smoke \
  --system-output test-results/linux -v

python3 -m fone_testing.reporting.allure.run --suite mcu-smoke-mcu \
  --results test-results/mcu -- tests/product/system/test_mcu_runtime.py \
  --mcu-state mcu --system-output test-results/mcu -v

python3 -m fone_testing.reporting.allure.run --suite mcu-smoke-mcu-standalone \
  --results test-results/standalone -- tests/product/system/test_mcu_runtime.py \
  --mcu-state mcu-standalone --system-output test-results/standalone -v

python3 -m fone_testing.reporting.allure.run --suite wifi-connectivity \
  --results test-results/wifi -- tests/product/networking/wifi/test_connectivity.py \
  --system-output test-results/wifi -v
~~~

These commands render HTML; install the [report runtime](reports.md#local-execution).
Wi-Fi also needs the [restricted router identity](wifi.md#ci-identity).

## Candidate qualification

The [profile descriptor](../../tests/profiles/qualification.py) defines selection
and resource relationships; [completion rules](../reference/result-contract.md#qualification-completion)
define success. The controller coordinates installation, state transitions,
and execution within one lease.

The profile changes MCU/Linux state and performs workloads and two Linux reboots.
Candidate reboot recovery checks the selected candidate. USB recovery then reads
the current runtime identity and initiates its own reboot, verifies a fresh boot
ID, and waits for the DUT USB device. It cannot pass solely because USB remained
present after a preceding testcase failed before restarting Linux. Each reboot
uses a 240-second recovery polling window; request and SSH probe time also consume
the shared qualification deadline, so this is not a strict total operation bound.
Running the complete profile must budget for both operations.
The CPU admission guard reserves 1,140 seconds of remaining run time, including
240 seconds of additional USB reboot recovery allowance. The overall deadline is unchanged.
The `after-reboot` inventory observes hardware after candidate recovery's attempt.
Its checkpoint name does not prove that the preceding transition succeeded;
the reboot testcase owns that verdict. USB recovery proves its separate transition afterward.
See [MCU state transitions](mcu.md#runtime-checks) for standalone operation
and the required return to Linux before Linux operations. A case without the
required runtime attempts bounded state-only readiness itself; a failed earlier
transition does not skip later checks. Workloads verify boot continuity and
readable thermal sensors before starting their own load; qualification does not
currently set the agent's optional upper-temperature limit.

[nightly-linux.yml](../../.github/workflows/nightly-linux.yml) provides scheduled,
manual, and reusable execution.
[test-integration.yml](../../.github/workflows/test-integration.yml) calls it manually.
An optional build number selects a successful build; an empty value selects
the latest successful dev bundle containing Linux and MCU.

TestOps dispatches the same complete profiles.
See [TestOps execution scope](reports.md#start-a-profile-from-testops).

~~~sh
python3 tools/resolve_candidate.py --with-mcu --output selection
python3 tools/build_workloads.py --help
python3 tools/run_nightly.py --help
~~~

The launcher invokes pytest from the checkout root:

~~~sh
python3 -m pytest -c pyproject.toml . --fone-profile qualification \
  --nightly-candidate-dir candidate --nightly-tools-dir workload-tools \
  --nightly-output test-results/qualification
~~~

Use `tools/run_nightly.py` for managed execution with report finalization.
The profile owns test paths; use the checkout root as the collection anchor.
Use saved selection metadata when downloading the candidate.
See [workload preparation](workloads.md) and [MCU installation](mcu.md).

## Workload profile

[profiles.py](../../src/fone_testing/execution/profiles.py) defines the workload
profile, parameters, phase order, and CPU admission budget.
The controller records those parameters and budgets in `summary.json`.

| Workload | Completion criterion |
| --- | --- |
| CPU | The configured verified computation completes without an integrity error |
| RAM | Required verified load and the complete memory-integrity pass finish |
| Storage | The complete test file is written and read back with matching checksums |
| Network | Requested directions complete with traffic recorded |
| Kernel selftests | Each selected invocation passes; all-skipped output is a failure |

Throughput and temperature are measurements unless separate thresholds are defined.
Interpret results using the recorded parameters, processed sizes, and conditions.
