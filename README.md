# fone-system-testing

Flipper One product tests and their execution framework. Tests are grouped by
product domain in `tests/product`; their bodies, assertions and case metadata
live there. `src/fone_testing` provides Linux/MCU adapters, lab access, execution
and reporting. `tests/profiles` selects domain tests, phases and checkpoints;
`tests/support` contains preparation checks.

## Setup

Use Linux and Python 3.11 or newer for framework validation and managed runs.
Windows also supports the local device baseline. Install the package in an isolated environment
so pytest, subprocesses and command-line tools use the same source revision.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements-test.txt
python3 -m pytest
python3 -m pytest --collect-only tests/product
```

Default pytest execution runs the framework's unit and integration tests without
hardware. The [local baseline](docs/SUITES.md#local-device-baseline) can check an
explicitly addressed device over SSH with USB connected to the same computer.
Managed smoke and qualification require an existing
[fo-lab](https://github.com/flipperdevices/flipperone-github-runner) lease. fo-lab
owns device preparation and restoration; tests use the leased resources.

## Documentation

| Document | Contents |
| --- | --- |
| [Architecture](docs/ARCHITECTURE.md) | Source layout, dependencies and helper ownership |
| [Execution profiles](docs/SUITES.md) | Test selection, commands and workload budgets |
| [Product metadata](docs/TAXONOMY.md) | Allure decorators, `fone_metadata` and TestOps mapping |
| [Components and steps](docs/COMPONENTS.md) | DUT API, fixtures and report steps |
| [Wi-Fi](docs/WIFI.md) | Temporary APs, router setup and cleanup |
| [Tool preparation](docs/TOOLS.md) | Builder environment and verified workload bundles |
| [MCU](docs/MCU.md) | Firmware conversion and runtime checks |
| [Allure](docs/ALLURE.md) | Reports, publication and profile execution from TestOps |
| [Result contract](docs/REPORTING.md) | Completion gates, history and evidence rules |
