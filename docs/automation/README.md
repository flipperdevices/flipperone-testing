# Test Automation

Instructions for developing and executing tests, command-line tools,
and standalone checks.
Select product scope through the [strategy](../strategy/overview.md)
and [priorities](../strategy/priorities.md).

| Document | Purpose |
| --- | --- |
| [Add or change a test](adding-tests.md) | Test body, profile selection, local collection, and results |
| [Environment setup](setup.md) | Python dependencies, framework validation, and device access |
| [Execution profiles](runs.md) | Inspect selection, prepare a profile, and run checks |
| [Workload preparation](workloads.md) | Builder environment, bundle preparation, and verification |
| [MCU firmware and runtime](mcu.md) | Image conversion, installation, standalone mode, and runtime checks |
| [Wi-Fi test access points](wifi.md) | Router setup, temporary AP ownership, and cleanup |
| [Functional network links](network-functions.md) | Independent USB NCM/AP peers, finite traffic, and scope limits |
| [Functional product checks](product-functions.md) | FlipCTL, apps, MediaBox, profiles, and Linux update transactions |
| [Charging measurements](charging.md) | Full charge cycles, charging under load, charge thresholds, and external load |
| [Reports and TestOps](reports.md) | Allure, publication, and profile execution from TestOps |

Standalone utilities in `tools/` may have their own dependencies and output.
See [command-line tools](../reference/architecture.md#command-line-tools)
for placement and documentation rules.

Use [collection and run records](runs.md#inspect-selected-tests) to inspect
the selection and actual outcomes for the checked-out revision.

The [reference](../reference/README.md) defines architecture, DUT API,
metadata, and the result contract.
