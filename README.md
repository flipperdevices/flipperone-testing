# Flipper One System Testing

Tests, tools, and testing documentation for Flipper One. Use this repository
for repeatable test runs, candidate assessment, and focused checks,
diagnostics, and measurements on a selected device or build.

## Repository contents

- `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e` — device checks grouped by component and cross-component scenario.
- `src/fone_testing` — device and lab adapters, execution, and reporting.
- `tests/framework` — unit and integration tests of shared transport, execution and reporting, independent of the product catalog.
- `tests/fixtures` — shared resource factories, observations and baseline lifetimes.
- `tests/preparation` — explicit preparation steps and installation receipts.
- `tools` — command-line utilities and standalone scripts.
- [Test data](test-data/README.md) — shared reference inputs, including audio samples.
- [Documentation](docs/README.md) — strategy, product test goals, workflows, and technical instructions.

## Developing tests

Use Linux with Python 3.11 or newer. Run commands from the repository root:

~~~sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements-test.txt
python3 -m pytest --collect-only tests/mcu tests/linux tests/flipctl tests/e2e
~~~

Start with [adding or changing a product test](docs/automation/adding-tests.md).
Default pytest execution validates the framework without hardware.
Run the relevant framework checks when changing shared code; CI runs hardware
workflows.
Product collection lists tests without preparing a device.
See [environment setup](docs/automation/setup.md) for Windows baseline access
and report dependencies.

Create a branch from current `main`. Keep product test bodies and assertions
in `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e`; add reusable device operations to their owning platform client
or adapter. Follow the [architecture](docs/reference/architecture.md) and
[metadata rules](docs/reference/pytest-metadata.md).
Validate affected framework behavior and collect the changed product tests
before review.

## Standalone checks and utilities

Use `tools/` for focused checks, diagnostic scripts, measurement tools,
and other testing utilities. A script may run on the host or directly on the DUT,
using its own dependencies and output format.

Document its purpose, runtime requirements, command, and expected output.
Reuse shared device operations where useful. Keep generated data outside `tools/`.
When a check becomes part of regular product acceptance, put its criteria
in `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e` and select it through an execution profile.

## Device runs and results

Choose an [execution profile](docs/automation/runs.md):

- The local device baseline observes the current device over SSH,
  with USB connected to the same host.
- Managed smoke, Wi-Fi, MCU, and qualification use an existing
  [fo-lab](https://github.com/flipperdevices/flipperone-github-runner) lease.
  fo-lab owns device preparation and baseline restoration.

The Nightly workflow pins one bundle at 04:00 UTC and calls Linux tests and
MCU tests on separate leases. Both suites can also run manually and report the
selected firmware versions and verified installation. Linux tests include functional
scenarios alongside the workloads and reboot checks. MCU tests install
the selected Linux/MCU pair and check MCU operation with Linux stopped and running.
Nightly then runs [MCU flash recovery](docs/automation/mcu.md#explicit-mcu-recovery-tests)
on the same MCU lease.
[MCU PR smoke](docs/automation/mcu.md#external-mcu-pr-builds) uses the same full
MCU qualification profile with the PR's exact UF2 and a pinned Linux bundle.
See the [qualification inputs](docs/automation/runs.md#candidate-qualification)
for the older update source, reserved network peers and runtime requirements.

[Reports and TestOps](docs/automation/reports.md) covers HTML reports,
publication, and starting a profile from TestOps.
The [result contract](docs/reference/result-contract.md) defines completion,
history, and evidence rules.

Use the [strategy](docs/strategy/overview.md) to select scope,
the [task workflow](docs/process/workflow.md) to track work,
and the [release cycle](docs/release/cycle.md) to assess a candidate for release.
