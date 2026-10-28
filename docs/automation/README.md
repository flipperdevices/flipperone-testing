# Test Automation

Instructions for developing and executing tests, command-line tools,
and standalone checks.
Select product scope through the [strategy](../strategy/overview.md)
and [priorities](../strategy/priorities.md).

| Document | Purpose |
| --- | --- |
| [Environment setup](setup.md) | Python dependencies, framework validation, and device access |
| [Execution profiles](runs.md) | Inspect selection, prepare a profile, and run checks |
| [Workload preparation](workloads.md) | Builder environment, bundle preparation, and verification |
| [MCU firmware and runtime](mcu.md) | Image conversion, installation, standalone mode, and runtime checks |
| [Wi-Fi test access points](wifi.md) | Router setup, temporary AP ownership, and cleanup |
| [Reports and TestOps](reports.md) | Allure, publication, and profile execution from TestOps |

Standalone utilities in `tools/` may have their own dependencies and output.
See [command-line tools](../reference/architecture.md#command-line-tools)
for placement and documentation rules.

Use [collection and run records](runs.md#inspect-selected-tests) to inspect
the selection and actual outcomes for the checked-out revision.

The [reference](../reference/README.md) defines architecture, DUT API,
metadata, and the result contract.
