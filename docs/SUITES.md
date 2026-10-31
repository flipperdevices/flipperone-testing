# Execution profiles

Product tests live under `tests/product`, grouped by capability. Profiles select
which checks execute and how the DUT is prepared. Engineering classification is
defined separately in [TAXONOMY.md](TAXONOMY.md).

| Profile | Collected items | Preparation | Workflow |
| --- | ---: | --- | --- |
| Linux smoke | 60 | State-only `linux` | `test-linux.yml`, `suite=smoke` |
| Wi-Fi | 8 | State-only `linux`, temporary AP controller | `test-linux.yml`, `suite=wifi` |
| MCU smoke | 8 per mode | State-only `mcu` or `mcu-standalone` | `test-mcu.yml` |
| Device baseline | 65 | Current Linux runtime, connected Wi-Fi and USB to the test host | Local execution |
| Linux + MCU qualification | 233 | Install the selected Linux + MCU bundle | `nightly-linux.yml` or `test-integration.yml` |

Unprofiled `tests/product` collection contains 99 execution variants, including
parameterized checks. Qualification selects original tests and repeats inventory
checks at three checkpoints, producing 233 mandatory items: 228 product results
and five preparation results. These are execution counts; repeated checkpoints
do not create separate TestOps case identities.

## Framework tests

```sh
python3 -m pytest
python3 -m pytest tests/framework/unit
python3 -m pytest tests/framework/integration
python3 -m pytest --collect-only tests/product
```

Default pytest execution selects `tests/framework`. Unit tests isolate parsers,
adapters and policies; integration tests exercise local pytest, CLI and process
behavior with fake devices. Shared doubles live in `tests/framework/fakes`.
Neither level uses hardware. Product collection alone does not prepare a DUT.

## Local device baseline

`device_baseline` selects checks from every product area: audio, boot, compute,
controls, display, firmware, networking, power, storage and system. It reuses the
60 Linux initialization/identity checks and adds five checks for RAM accounting,
battery readings, an existing Wi-Fi link, Linux service-manager state and
host/DUT USB identity.

Direct execution reads the current image without selecting firmware, rebooting,
running stress workloads or changing NetworkManager profiles. It needs Python 3,
`ip`, `systemctl`, `udevadm` and noninteractive `sudo` on the DUT. Keep Wi-Fi
associated and USB connected to the same computer that runs pytest.

Pass `--dut-host` to use direct SSH instead of a fo-lab lease. `--dut-user`
defaults to `user`; `--dut-port` defaults to 22. `--dut-identity` selects an
OpenSSH key. For password authentication, put the password in `FONE_DUT_PASSWORD`.
Linux requires `sshpass`; Windows requires OpenSSH and PuTTY `plink` on PATH.
Windows password authentication pins the observed SSH host key before login and
uses a temporary password file outside evidence, removed during fixture teardown.

Windows PowerShell, after installing the project and the report runtime from
[ALLURE.md](ALLURE.md):

```powershell
$env:FONE_DUT_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'DUT password' -AsSecureString)).Password
try {
    python -m fone_testing.reporting.allure.run --suite device-baseline --results test-results/device-baseline --full-profile -- tests/product -m device_baseline --dut-host 192.168.88.226 --dut-user user --system-output test-results/device-baseline -v
} finally {
    Remove-Item Env:FONE_DUT_PASSWORD
}
```

With configured SSH key authentication:

```sh
python3 -m fone_testing.reporting.allure.run --suite device-baseline \
  --results test-results/device-baseline --full-profile -- tests/product \
  -m device_baseline --dut-host 192.168.88.226 --dut-user user \
  --system-output test-results/device-baseline -v
```

Use a fresh results directory for each run. Direct mode accepts only baseline
checks. The initial observed build/kernel/profile is recorded as that run's
baseline; the identity check verifies continuity against it, without claiming
installation or validation of an externally selected firmware candidate.

The checks verify software-visible readiness: ALSA/DRM/evdev nodes, bound
drivers, reported resource state and USB enumeration. Initialization checks also
compare the inventory with the F0B1C2 engineering board with 8 GiB RAM: power ICs
and rail monitors on I2C, on-board USB link speeds, Type-C ports, MCU functions, cpufreq
limits, installed RAM, thermal zone readings, UFS health and RTC agreement with
the system clock. The MCU power, regulator and thermal functions have no Linux
driver yet, so their registration is checked together. Board-specific topology
and limits live in [board_expectations.py](../tests/product/board_expectations.py);
checks using that contract fail explicitly if the Linux model is not F0B1C2.
RTC readiness/time agreement and UFS readiness/health each form one result.
CPU/RAM checks do not run computation or memory-integrity workloads. USB verification matches the gadget's
serial number to the host device; it does not transfer data through each USB
function. MCU CLI and physical audio/button/display behavior require their own
execution paths and fixtures.

## Smoke execution

Run inside an existing fo-lab lease, with one smoke platform per invocation and a
fresh results directory. Linux smoke prepares state once across its domain
modules and shares one inventory per checkpoint. MCU mode leaves CPU power
unchanged; standalone mode requires no running CPU application.

```sh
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
```

These commands render HTML; install the report runtime as described in
[ALLURE.md](ALLURE.md). Wi-Fi also needs the restricted router identity described
in [WIFI.md](WIFI.md).

## Candidate qualification

The descriptor in [qualification.py](../tests/profiles/qualification.py) declares
test selectors, fourteen ordered phases, checkpoints and prerequisites. The
product test bodies and metadata remain in their domains. Support checks verify
the tool bundle, establish the workload baseline, record initial MCU uptime and
switch the DUT into and out of standalone MCU mode.

After candidate installation, the `mcu-standalone` phase requests
`fo state dut0 mcu-standalone` to stop Linux and the CPU app. It executes the
eight MCU smoke checks, acceptance of a haptic effect request and a scan of the
MCU's power I2C bus; see [MCU.md](MCU.md).
The desktop check requires that no app is running. A separate
mandatory support check starts Linux again and refreshes the lease's SSH data,
even if a standalone check fails. Linux-dependent checks require that restart to
succeed. The existing `mcu-before` and `mcu-after-reboot` groups run with Linux up.

The qualification uses one lease for candidate installation, Linux/MCU checks,
workloads, Wi-Fi and planned reboot. It requires all mandatory items to complete
successfully. Filtering, skipping, interruption and failed prerequisites fail
the completion gate. Rules are defined in [REPORTING.md](REPORTING.md).

The workflow [nightly-linux.yml](../.github/workflows/nightly-linux.yml) declares a
daily 03:00 UTC schedule, manual dispatch and a reusable entry point.
[test-integration.yml](../.github/workflows/test-integration.yml) calls it manually.
Selection accepts an optional successful build number; an empty value selects
the latest successful dev bundle containing both Linux and MCU.

TestOps can dispatch the product workflows with the same profile inputs and
receive results in its originating launch. These runs execute complete profiles;
see [TestOps setup and execution scope](ALLURE.md#start-a-profile-from-testops).

The source-checkout tools expose candidate selection, workload preparation and
qualification as separate commands:

```sh
python3 tools/resolve_candidate.py --with-mcu --output selection
python3 tools/build_workloads.py --help
python3 tools/run_nightly.py --help
```

The launcher invokes pytest with the checkout root as its collection anchor:

```sh
python3 -m pytest -c pyproject.toml . --fone-profile qualification \
  --nightly-candidate-dir candidate --nightly-tools-dir workload-tools \
  --nightly-output test-results/qualification
```

Use `tools/run_nightly.py` for a managed run with report finalization. The profile
owns test paths; do not combine `--fone-profile` with individual test paths.
Filtering remains visible to the completion gate and cannot produce a passing
partial qualification.

Use saved selection metadata for download so preparation and installation refer
to the same candidate. See [TOOLS.md](TOOLS.md) and [MCU.md](MCU.md).

## Workload profile

`execution/profiles.py` defines `peak-smoke` and its workload parameters.

| Workload | Budget and acceptance |
| --- | --- |
| CPU | 120 seconds, all cores, `stress-ng --cpu-method all --verify` |
| RAM | 60 seconds total: 45 seconds of verified VM load, two workers sharing 512 MiB, then a complete `memtester 16M 1` pass |
| UFS | One private 128 MiB file; complete write and CRC32C readback within 60 seconds |
| Ethernet | 60 seconds per direction; completed intervals and positive traffic |
| Kernel selftests | pidfd, membarrier single/multi and rseq as separate invocations |

CPU admission requires at least 15 minutes of overall qualification time remaining.
Partial integrity passes and mandatory selftest skips fail qualification. Workload
success checks completion and correctness; throughput and temperature are
diagnostic measurements. The profile's coverage is limited to these workloads;
full-memory and endurance testing require separate profiles.
