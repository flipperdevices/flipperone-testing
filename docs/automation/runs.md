# Execution Profiles

Product tests live under `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e`, grouped by capability.
Profiles select tests and define device preparation.
[Pytest metadata](../reference/pytest-metadata.md) classifies results separately.

| Profile | Purpose | Preparation | Entry point |
| --- | --- | --- | --- |
| Linux smoke | Check Linux runtime readiness | State-only `linux` | `test-linux.yml`, `suite=smoke` |
| Wi-Fi | Check connectivity using controlled access points | State-only `linux` and temporary AP controller | `test-linux.yml`, `suite=wifi` |
| MCU smoke | Check MCU runtime in the selected mode | State-only `mcu` or `mcu-standalone` | `test-mcu.yml` |
| Device baseline | Observe the current device runtime | Existing Linux runtime, USB to the test host | Local execution |
| Nightly | Run Linux tests and MCU tests for one bundle | Separate managed leases | `nightly.yml` |
| Linux tests | Qualify Linux, workloads, reboot and functional features | Install the selected Linux image and paired MCU | `nightly-linux.yml` |
| MCU tests | Qualify the selected MCU with Linux stopped and running | Install the selected Linux/MCU pair | `nightly-mcu.yml` |
| PR MCU smoke | Full MCU qualification of the exact PR UF2 | Install a pinned Linux bundle and the PR MCU image | `pr-mcu-smoke.yml` |

## Inspect selected tests

Use collection from the checked-out revision to inspect test selection:

~~~sh
python3 -m pytest --collect-only -q tests/mcu tests/linux tests/flipctl tests/e2e
python3 -m pytest --collect-only -q tests/mcu tests/linux tests/flipctl tests/e2e -m device_baseline
python3 -m pytest --collect-only -q tests/mcu tests/linux tests/flipctl tests/e2e -m linux_smoke
python3 -m pytest --collect-only -q -c pyproject.toml . --fone-profile qualification
~~~

Collection resolves selectors and parametrization without preparing a DUT.
Use the selector from another execution command to inspect that set.
The optional local pre-commit hook collects all tests without running them.
Enable it with `git config core.hooksPath .githooks`.
The [qualification descriptor](../../tests/profiles/qualification.py)
defines ordered selections, checkpoints, and the runtime each selection needs.
Earlier testcase outcomes never determine whether another testcase runs.
Module markers and parametrization define independent product selections.

Collection shows planned execution. Run results show what actually executed,
including skips, failures, parameters, and checkpoints.
Repeated checkpoints count as executions of the same case.
Use [identity rules](../reference/result-contract.md#identity-and-history)
when comparing case history.

Nightly and Release Candidate run their declared qualification selections. Linux and MCU
profiles share test bodies and repeat observations at their declared checkpoints.
Use collection to inspect the current selection; qualification records the
resolved plan and actual execution in `native-checks.json`.

Linux qualification includes the read-only runtime checks, complete profile
catalog and Desktop-Computer/Basic boot/rollback scenarios, MediaBox HDMI playback,
real user updates and corrupt-package recovery. The HDMI receiver must be
leased as `hdmi-rx`. SD write/read verification runs when media is available; see
[storage preparation](../product/compute-storage.md).

`suite=baseline` in `test-linux.yml` remains a focused rerun of the
`device_baseline and not linux_smoke` checks: RAM accounting, battery capacity,
service-manager state and host/DUT USB identity. Wi-Fi association and IPv4
readiness are already covered by the controlled Wi-Fi connection tests, so
the weaker pre-associated-network-only case was removed.

New product cases are discovered by pytest without registration in a full catalog.
Add them to a profile when that workflow should select them. Framework checks do
not prescribe the contents of product suites.

## Framework tests

~~~sh
python3 -m pytest
python3 -m pytest tests/framework/transport
python3 -m pytest tests/framework/execution tests/framework/reporting
~~~

Default execution selects `tests/framework` and checks shared mechanisms with
local processes and protocol fixtures, grouped by the mechanism they exercise.
It requires no hardware. Product collection does not prepare a DUT.

## Linux inventory

Linux smoke, the local device baseline, and qualification share initialization
checks. Qualification repeats the selected inventory checks before workloads,
after workloads, and after the planned reboot.

Board-specific checks use the
[F0B1C2 engineering board contract](../../tests/linux/board_expectations.py)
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
Baseline checks read that state without installing firmware, rebooting,
running stress workloads, or changing network profiles.
Selected test assertions define the verified scope; use collection and run results
to determine which observations were made.

Keep USB connected to the computer running pytest.
See [device access requirements](setup.md#device-access) for host and DUT dependencies.

Replace `DUT_HOST` with the device address.
`--dut-host` selects direct SSH instead of a fo-lab lease.
It supports Linux tests independently of their scenario markers. The selected
tests own their actions and required resources; MCU console and managed
qualification runs require fo-lab. Direct SSH uses the current image.
`--dut-user` defaults to `user`; `--dut-port` defaults to 22.
Use `--dut-identity` for an OpenSSH key.
For password authentication, set `FONE_DUT_PASSWORD`.
Windows pins the observed SSH host key before login and uses a temporary password
file outside evidence, removed during teardown.

Windows PowerShell, after installing the [report runtime](reports.md#local-execution):

~~~powershell
$env:FONE_DUT_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'DUT password' -AsSecureString)).Password
try {
    python -m fone_testing.reporting.allure.run --suite device-baseline --results test-results/device-baseline --full-profile -- tests/mcu tests/linux tests/flipctl tests/e2e -m device_baseline --dut-host DUT_HOST --dut-user user --system-output test-results/device-baseline -v
} finally {
    Remove-Item Env:FONE_DUT_PASSWORD
}
~~~

With SSH key authentication:

~~~sh
python3 -m fone_testing.reporting.allure.run --suite device-baseline \
  --results test-results/device-baseline --full-profile -- tests/mcu tests/linux tests/flipctl tests/e2e \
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
  --results test-results/linux -- tests/mcu tests/linux tests/flipctl tests/e2e -m linux_smoke \
  --system-output test-results/linux -v

python3 -m fone_testing.reporting.allure.run --suite mcu-smoke-mcu \
  --results test-results/mcu -- tests/mcu/test_runtime.py \
  --mcu-state mcu --system-output test-results/mcu -v

python3 -m fone_testing.reporting.allure.run --suite mcu-smoke-mcu-standalone \
  --results test-results/standalone -- tests/mcu/test_runtime.py \
  --mcu-state mcu-standalone --system-output test-results/standalone -v

python3 -m fone_testing.reporting.allure.run --suite wifi-connectivity \
  --results test-results/wifi -- tests/linux/networking/wifi/test_connectivity.py \
  --system-timeout-seconds 900 --system-output test-results/wifi -v
~~~

These commands render HTML; install the [report runtime](reports.md#local-execution).
Wi-Fi also needs the [restricted router identity](wifi.md#ci-identity).
The Wi-Fi file includes the station transfer case, so `suite=wifi` runs it with a
900-second execution budget inside a 30-minute job timeout.

## Candidate qualification

The [profile descriptor](../../tests/profiles/qualification.py) defines selection
and runtime readiness; [completion rules](../reference/result-contract.md#qualification-completion)
define success. The controller coordinates installation, state transitions,
and execution within each suite's lease.

The workload and recovery phases perform two Linux reboots; profile boot and
update scenarios perform their own additional reboots.
Candidate reboot recovery checks the selected candidate. USB recovery then reads
the current runtime identity and initiates its own reboot, verifies a fresh boot
ID, and waits for the DUT USB device. It cannot pass solely because USB remained
present after a preceding testcase failed before restarting Linux. Each reboot
uses a 240-second recovery polling window; request and SSH probe time also consume
the shared qualification deadline, so this is not a strict total operation bound.
Running the complete profile must budget for both operations.
The CPU admission guard requires 11,340 seconds remaining: the existing
1,140-second workload/recovery allowance plus 10,200 seconds reserved for the
functional tail. The default qualification window is 12,600 seconds (210 minutes).
The workflow admits a run only when at least 200 minutes remain before its
250-minute dispatch cutoff; queueing and preparation consume that allowance.
The window is assigned before the final firmware download, which also consumes
it. The job timeout is 280 minutes, leaving room for bounded report finalization.
These are admission limits, not a guarantee that every operation's maximum
timeout can fit simultaneously. Missing remaining time fails that case visibly.
The `after-reboot` inventory observes hardware after candidate recovery's attempt.
Its checkpoint name does not prove that the preceding transition succeeded;
the reboot testcase owns that verdict. USB recovery proves its separate transition afterward.
The MCU profile checks the selected MCU with Linux stopped, then restarts
the baseline Linux to check MCU behavior with the CPU app running. See
[MCU state transitions](mcu.md#runtime-checks). A case without the required
runtime attempts bounded state-only readiness itself. Workloads verify boot continuity and
readable thermal sensors before starting their own load; qualification does not
currently set the agent's optional upper-temperature limit.

[Nightly](../../.github/workflows/nightly.yml) runs daily at 04:00 UTC and also
accepts manual dispatch. The hour follows the nightly update-bundle build
(03:15 UTC) and its PR Linux smoke on the same DUT, so Nightly tests that
day's bundle and the smoke does not wait behind it. It pins one successful dev bundle, runs
[Linux tests](../../.github/workflows/nightly-linux.yml) first, then runs
[MCU tests](../../.github/workflows/nightly-mcu.yml) even if Linux tests fail.
The jobs use separate leases on the single real DUT.

Nightly finishes the MCU job with a separate [flash recovery step](mcu.md#explicit-mcu-recovery-tests)
after the Linux-online embedded units. It reuses the MCU lease and requires
a qualified f2 place with recovery and fault injection enabled.

Both suites also accept manual dispatch with an optional `build_number`.
An empty value selects the latest successful dev bundle. Each job shows the
selected versions in its GitHub summary and includes the verified installation
in its Allure results. Linux tests run with the paired MCU and retain its
identity and continuity checks around Linux reboot.

The final `functional-features` phase runs applications, MediaBox, profiles,
Linux profile update, USB/AP peer traffic, Wi-Fi station transfer across an
access point interruption and hidden Wi-Fi without using earlier
testcase verdicts as gates. Each new case checks live Linux and MCU identity
against the selected candidate before its own action. A failure in this phase
fails qualification; unavailable implementations or peers are not skipped.

Configure these explicit resource inputs:

- `linux_update_source_build`: an actual older numeric rootfs build for the
  product update transaction. Empty inputs and scheduled runs use repository
  variable `FONE_LINUX_UPDATE_SOURCE_BUILD`. With neither, the helper takes the
  newest older build of the candidate's channel from the product updater's own
  list (`update-profile --list --all`). The update target is always the
  selected candidate's rootfs `BUILD_ID`, not its bundle build number. The helper
  bootstraps the older root on an isolated filesystem, then upgrades it to that
  target and rolls back without changing the running root.
- `network_links_json`: one-line reserved USB/AP topology without passwords or
  private keys. Empty inputs and scheduled runs use repository variable
  `FONE_NETWORK_LINKS_JSON`. Peer key and known-host files must already be
  available inside the job at the declared paths.

Nightly forwards these inputs to Linux tests. Missing network inputs fail the affected
cases independently. Real user-update cases target the selected rootfs build.
An explicit older source overrides automatic selection of an older published
release rootfs; both user-update cases reuse the pinned source within the lease.
See [product functional checks](product-functions.md) and
[network functional checks](network-functions.md) for runtime and cleanup limits.

TestOps dispatches the same complete profiles.
See [TestOps execution scope](reports.md#start-a-profile-from-testops).

~~~sh
python3 tools/resolve_candidate.py --with-mcu --output selection
python3 tools/resolve_candidate.py --with-mcu --download --output mcu-candidate
python3 tools/build_workloads.py --help
python3 tools/run_nightly.py --help
~~~

The launcher invokes pytest from the checkout root:

~~~sh
FO_TEST_LINUX_UPDATE_SOURCE_BUILD=OLDER_ROOTFS_BUILD \
python3 -m pytest -c pyproject.toml . --fone-profile qualification \
  --nightly-candidate-dir candidate --nightly-tools-dir workload-tools \
  --nightly-output test-results/qualification \
  --network-links-config /run/qa/network-links.json
~~~

Use `tools/run_nightly.py` for managed execution with report finalization.
Select `--profile qualification-linux` or `--profile qualification-mcu` to
match the individual workflows. The default `qualification` profile combines
both sets on one lease and requires both candidate images.
Replace `OLDER_ROOTFS_BUILD` with an actual older numeric source build.
The profile owns test paths; use the checkout root as the collection anchor.
Use saved selection metadata when downloading the candidate.
See [workload preparation](workloads.md) and [MCU installation](mcu.md).

## Workload profile

[workload_parameters.py](../../tests/linux/workloads/workload_parameters.py) defines the
selected workload settings. The tests and standalone DUT program use the same
module. [qualification.py](../../tests/profiles/qualification.py) selects the
checks, order and admission budgets; `execution` coordinates that selection.
The controller records the supplied settings and budgets in `summary.json`.

| Workload | Completion criterion |
| --- | --- |
| CPU | The configured verified computation completes without an integrity error |
| RAM | Required verified load and the complete memory-integrity pass finish |
| Storage | The complete test file is written and read back with matching checksums |
| Network | Requested directions complete with traffic recorded |
| Kernel selftests | Each selected invocation passes; all-skipped output is a failure |

Throughput and temperature are measurements unless separate thresholds are defined.
Interpret results using the recorded parameters, processed sizes, and conditions.
