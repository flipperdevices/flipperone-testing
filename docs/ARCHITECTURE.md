# Project architecture

Product capabilities determine code ownership. Linux and MCU clients provide
platform access; transports, lab access and external equipment provide
infrastructure. TestOps labels classify results independently of source paths.

## Source layout

```text
src/fo_testing/
  runtime/          run context, DUT composition, errors, artifacts and steps
  domains/          capability-specific operations, observations and parsers
    boot/
    compute/
    firmware/
    networking/
      ethernet/
      wifi/
    power/
    storage/
  platforms/        Linux inventory/workload access and MCU command access
  infrastructure/   transports, fo-lab, external equipment and tool building
  execution/        qualification phases, prerequisites and workload profiles
  reporting/        Allure, TestOps export and sanitized evidence
  pytest_plugin/    pytest hooks, fixtures and metadata validation
  agents/linux/     standalone programs delivered to the DUT
tests/
  framework/
    unit/           isolated parser, adapter and policy tests
    integration/    local pytest, CLI and process tests with fake devices
    fakes/          shared device, AP and workload test doubles
  product/          test bodies, product assertions, parameters and Allure metadata
    <domain>/       capability tests and domain-specific assertion helpers
    linux_assertions.py   shared inventory assertions
    system/         MCU smoke and cross-domain qualification
tools/              thin command-line entry points for source checkouts
docs/               architecture and operating rules
```

Create a directory when it has an implementation. Keep generated workload bundles
in `workload-tools/` or an explicit output directory; `tools/` contains source code.

## Responsibilities and dependencies

| Area | Owns |
| --- | --- |
| `domains` | Capability-specific operations, parsed observations and protocol validation |
| `platforms` | Linux/MCU access and shared platform protocol framing |
| `infrastructure/transports` | Commands and file transfers with bounded timeouts |
| `infrastructure/lab` | Access to the resources of an existing fo-lab lease |
| `infrastructure/equipment` | External equipment and temporary resource ownership |
| `runtime` | Resources shared within a run and assembly of the DUT API |
| `execution` | Phase order, prerequisites, deadlines and qualification completion |
| `reporting` | Serialization, sanitization, rendering and export of results |
| `pytest_plugin` | Fixture assembly, collection rules and reporting hooks |
| `tests/product` | Product scenarios, expected results, parameters and case metadata |

`RunContext` contains the resources of one existing lease. `Dut` assembles domain
and platform adapters over that context. `PreparedDut` prepares smoke state;
the qualification controller manages candidate installation and ordered phases.
Both use the shared DUT API.

`LocalDut` connects to an explicitly addressed device for the read-only baseline.
It records the current Linux identity and uses the same domain API without a
fo-lab lease. Other profiles retain their managed preparation and restoration.

Domain operations use the context's transport and reporting facade. They do not
import a qualification entry point. Transports do not select firmware or define
acceptance criteria. Product `test_*` functions, acceptance assertions and Allure
case decorators belong in `tests/product`. Domain, platform and infrastructure
modules do not import pytest or the test tree. Payload structure, units and
internal consistency are validated by the parsers that read the protocol.

Agents run on the DUT without the host package installed. Keep them self-contained
and limited to the Python standard library. Command-line files in `tools/` delegate
to package modules so execution policy has one implementation.

## Helper ownership

Keep a helper beside the domain or adapter whose concepts it uses. Extract shared
code when independent consumers need the same behavior. Avoid a global `utils.py`:
it hides ownership and makes unrelated code depend on one module.

| Responsibility | Location |
| --- | --- |
| Battery diagnostic parsing | `domains/power/parsers.py` |
| Audio initialization expectations | `tests/product/audio/test_initialization.py` |
| Linux inventory assertions | `tests/product/linux_assertions.py` |
| Linux identity comparison | `tests/product/firmware/assertions.py` |
| MCU continuity across checkpoints | `tests/product/boot/assertions.py` |
| MCU property framing | `platforms/mcu/parsers.py` |
| Candidate installation contract | `domains/firmware/contracts.py` |
| NetworkManager profile generation | `agents/linux/wifi.py` |
| Temporary AP lifecycle and router scripts | `infrastructure/equipment/mikrotik/` |
| SSH execution | `infrastructure/transports/commands.py` |
| Artifact JSON I/O | `runtime/artifacts.py` |
| Evidence sanitization | `reporting/evidence/` |

## Tests and fixtures

Framework unit tests isolate parsers, adapters and policy. Framework integration
tests exercise local pytest, CLI and process behavior with fake devices. Both run
without hardware and use shared doubles from `tests/framework/fakes`.

Product tests live under their capability in `tests/product`. Cross-domain
qualification lives under `tests/product/system/qualification`. Its
`device_checks.py` composes the test classes from domain `test_*.py` modules at
named checkpoints. Import collected classes under aliases without the `Test`
prefix so pytest does not collect them again in the importing module. Module
markers select smoke or baseline only in their declaring module.

Keep complete test bodies in domain `test_*.py` files. Shared product assertion
helpers live beside their tests; `src` supplies the operations and observations
they use. This keeps expected behavior visible in the test suite and prevents
the framework package from depending on tests.

Preparation happens once per session; device inventory is cached per checkpoint
to keep observations consistent within it.

Run one smoke platform per invocation. Managed profiles consume an existing lease; fo-lab
performs device preparation and final baseline restoration. Wi-Fi fixtures own
their temporary APs and DUT connection state, including cleanup watchdogs.

## Reporting boundaries

Use native Allure decorators for case names and requirement associations, and
`fo_metadata` for Engineering View fields. The generic step facade in
`runtime/steps.py` reports operations inside a case. Its reporting adapter handles
sanitization without capturing operation arguments automatically.

The HTML report includes product, framework and preparation outcomes. TestOps
receives product results and their referenced evidence. See
[TAXONOMY.md](TAXONOMY.md) and [REPORTING.md](REPORTING.md).
