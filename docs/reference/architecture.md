# Project Architecture

Product capabilities determine code ownership. Linux and MCU clients provide
platform access; transports, lab access and external equipment provide
infrastructure. TestOps labels classify results independently of source paths.

## External contracts

Names used by external services must match their contracts: the `fo` CLI,
fo-lab lease variables and paths, `fo-test:*` images, the workload runtime
manifest kind, installed MikroTik resources and broker protocol, and the
`FO_WIFI_SSH_KEY_B64` secret.

## Source layout

```text
src/fone_testing/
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
    linux/tools.py  workload tool commands, bundle guard and delivery (dut.tools)
    linux/scenarios.py  scenario delivery, launch and the reply parser (dut.scenarios)
    linux/workloads.py  stage table, command plans and stage judgement (dut.workloads)
  infrastructure/   transports, fo-lab, external equipment and tool building
  execution/        qualification phases, prerequisites and workload profiles
  reporting/        Allure, TestOps export and sanitized evidence
  pytest_plugin/    pytest hooks, fixtures and metadata validation
  scenarios/        scenario files, delivered and started by platforms/linux/scenarios.py,
                    never imported by the host:
                    sessions: wifi.py, network_link.py, profiles.py, user_update.py,
                      media_playback.py, mcu_interconnect.py
                    product scenarios, sharing _panel.py: flipctl_ipc.py,
                      flipctl_frame.py, apps_remove.py, apps_unknown.py,
                      apps_lifecycle.py, mediabox_service.py
                    profile scenarios, sharing _profile_volume.py (user_update.py
                      too): profile_tools_lifecycle.py, linux_update.py
                    stage scenarios, sharing _watchdog.py: health.py, storage.py,
                      kselftest.py, launcher.py
  agents/linux/     programs sent to the DUT as python3 -c source: inventory.py and
                    user_update_control.py
tests/
  framework/
    unit/           isolated parser, adapter and policy tests
    integration/    local pytest, CLI and process tests with fake devices
    fakes/          shared device, AP and workload test doubles
  product/          test bodies, product assertions, parameters and Allure metadata
    <domain>/       capability tests and domain-specific assertion helpers
    linux_assertions.py   shared inventory assertions
    system/         MCU runtime and USB checks
  profiles/         explicit selections, phase order and checkpoints
  support/          preparation checks used by execution profiles
tools/              command-line entry points, focused checks and diagnostic utilities
docs/               strategy, product scope, workflows and framework documentation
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
| `tests/profiles` | Test selectors, ordered phases, checkpoints and prerequisites |
| `tests/support` | Preparation checks excluded from product TestOps coverage |
| `tools` | Framework CLI entry points and standalone testing utilities |

`RunContext` contains the resources of one run, using an existing lease or
an explicit local connection. `Dut` assembles domain and platform adapters
over that context. `PreparedDut` prepares smoke state;
the qualification controller manages candidate installation and ordered phases.
Both use the shared DUT API.

`LocalDut` connects to an explicitly addressed device for the read-only baseline
or the explicitly selected `user_update` cases. It records the current Linux
identity and uses the same domain API without a fo-lab lease. Live user-update
cases own their test profiles and restore the original root. Other profiles
retain their managed preparation and restoration.

Domain operations use the context's transport and reporting facade. They do not
import a qualification entry point. Transports do not select firmware or define
acceptance criteria. Product `test_*` functions, acceptance assertions and Allure
case decorators belong in `tests/product`. Domain, platform and infrastructure
modules do not import pytest or the test tree. Payload structure, units and
internal consistency are validated by the parsers that read the protocol.

### Tools layer

The host builds tool argv and checks limits; the DUT launcher runs a plan and
knows no tool. `dut.tools.<tool>` (`stress_ng`, `memtester`, `iperf3`, in
`platforms/linux/tools.py`) returns a command dictionary and raises `ValueError`
for a value outside its limits before any SSH call; `dut.tools.ensure()` checks
the DUT bundle by hash and delivers it when it differs. `dut.workloads` puts
those commands into a command plan, and `scenarios/launcher.py` runs the plan as
one of the stages of its allow-list `LAUNCH_STAGES`. The baseline, final-check,
storage and selftest stages are scenario files of their own. Domains reach every
stage only through `dut.workloads`, which names the stage; its `STAGES` table
names the scenario. The tool tar carries only the bundle's `tools/`; see
[workload tools](dut-api.md#workload-tools) and
[stage scenarios](dut-api.md#stage-scenarios).

### Scenario runner

`dut.scenarios` (`platforms/linux/scenarios.py`) is the only host module that
reads the scenario directory and the only way a domain starts a scenario file
on the DUT. Each call is one SSH call whose delivery check verifies the file
and its declared siblings by sha256 before the launch; it exits 97 when one is
absent, stale or a link, and the host then uploads them and runs the same call
once more. 96 (a request or result file that exists or cannot be written) and
the bundle check's 95 are the other guard codes; a scenario file exits only 0,
1 or 2. Launch
options add the wrappers a call needs: `sudo`, a transient unit, a private mount
namespace, an outer `timeout`, the tool bundle's `PATH`.

Every scenario answers with one reply envelope, and one parser reads it:
`Scenarios.reply` checks the schema and that the exit code matches the status,
replays the reply's `steps` as report steps, attaches it once and raises a
failed reply as exactly `Failure`, or as the caller's own exception for an
`error_code` it maps. Apart from this module, only the readers of programs sent
as `python3 -c` source (`platforms/linux/client.py`,
`domains/profiles/user_update.py`), the reserved network peer's reply
(`domains/networking/links/client.py`: the lab peer answers with its own flat
object, not an envelope) and the stage lease shown in a report step
(`platforms/linux/workloads.py`) parse a last JSON line. See
[scenario files](dut-api.md#scenario-files) and
[scenario replies](result-contract.md#scenario-replies).

### Scenario files

Scenario files and agents run on the DUT without the host package installed.
Each is one file limited to the Python standard library; a scenario file may also
import the siblings declared for it in `SIBLINGS`, which are delivered with it.
`wifi.py`, `network_link.py`, `inventory.py` and `user_update_control.py` import
no sibling: each also runs alone, as the Wi-Fi rollback copy, on the network peer
or as source in argv. No file stem may be a standard-library module name, since
it would shadow that module for every file in its directory.

A scenario file is one session with its own state and cleanup. Independent
scenarios get a file each, started as `<file>.py run` with only their inputs in
the request. Actions that share state stay verbs of one session file: a Wi-Fi
`join` and its `release`, a live profile and its `cleanup`, a user update and
its `cleanup`, the actions of the Kodi smoke. Code that several files of one
family share lives in a helper module whose name starts with `_`: `_watchdog.py` for the
stage scenarios, `_panel.py` for the product scenarios and `_profile_volume.py`
for the profile scenarios and user-update. A helper is delivered with every file
that declares it, is never started (a started name cannot begin with `_`) and is
reached only as `<helper>.<name>`, never with `from <helper> import …`, so a
helper's own state and a test's patch have one module object.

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
| NetworkManager profile generation | `scenarios/wifi.py` |
| Scenario delivery and launch: the delivery check, launch options, listeners and removal (`dut.scenarios`) | `platforms/linux/scenarios.py` |
| The reply envelope parser: schema, exit rule, step replay, attachment and the exception a failed reply raises (`scenario_reply`, `scenario_failure`, `Scenarios.reply`) | `platforms/linux/scenarios.py` |
| Product action to scenario file, title and request keys (`SCENARIOS`), `HelloAppCloseTimeout` | `domains/applications/operations.py` |
| Profile action to scenario file and title (`SCENARIOS`) | `domains/profiles/operations.py` |
| Workload tool argv and limits, the by-hash bundle guard and bundle delivery (`dut.tools`) | `platforms/linux/tools.py` |
| Stage table `STAGES`, command plan shape, tool launches, background readiness and stage judgement | `platforms/linux/workloads.py` |
| Services every stage scenario shares: stop flag, lease, telemetry monitor, process-group commands, baseline gate, history rotation, request read, the stage scaffold and the stage's reply envelope (`print_reply`) | `scenarios/_watchdog.py` |
| What the product scenarios share: journal, panel client, FlipCTL service environment, app inventory and `serve` (request check, raise-once SIGTERM handler, reply envelope) | `scenarios/_panel.py` |
| What the profile scenarios and user-update share: journal, tool runner, `stop_process`, the disposable Btrfs volume, `profile_build` and `serve` | `scenarios/_profile_volume.py` |
| Launcher of command plans for the stages in `LAUNCH_STAGES` (it names no tool) | `scenarios/launcher.py` |
| Baseline and final kernel health check | `scenarios/health.py` |
| UFS, removable and after-reboot storage stages | `scenarios/storage.py` |
| Kernel selftests | `scenarios/kselftest.py` |
| Name of the retained storage reference (`STORAGE_REFERENCE`) | `domains/storage/operations.py` |
| Temporary AP lifecycle and router scripts | `infrastructure/equipment/mikrotik/` |
| SSH execution, helper replies and command timeouts | `infrastructure/transports/commands.py` |
| Lease file access and SSH connection validation | `infrastructure/lab/lease.py` |
| Every `fo` command line sent to the fo-lab runner (state, prepare, upload, uart, wait) and their scrubbed reports | `infrastructure/lab/client.py` |
| Artifact JSON I/O | `runtime/artifacts.py` |
| Credential rules for every text and JSON output | `reporting/evidence/redaction.py` |
| Strict JSON loading of evidence | `reporting/evidence/strict_json.py` |
| Evidence sanitization | `reporting/evidence/` |
| Metric keys, titles and units | `reporting/allure/metric_definitions.py` |

## Command-line tools

Keep framework entry points in `tools/` as thin wrappers around package modules,
so execution policy has one implementation.

Standalone checks, diagnostic scripts and measurement utilities may keep their
own implementation in `tools/` and run with their own dependencies and output.
Group them by capability, such as `tools/power/`, when needed.
Create a directory when adding its first tool.

For each utility, document its purpose, whether it runs on the host or DUT,
dependencies, invocation, output and any device state it changes.
Keep generated data outside the source tree or in an ignored output directory.

Reuse domain or adapter operations when they fit. Extract shared implementation
when independent consumers need it. Checks adopted for regular product acceptance
belong in `tests/product` with case metadata and an execution profile.

## Tests and fixtures

Framework unit tests isolate parsers, adapters and policy. Framework integration
tests exercise local pytest, CLI and process behavior with fake devices. Both run
without hardware and use shared doubles from `tests/framework/fakes`.

Product tests live under their capability in `tests/product`. The qualification
descriptor in `tests/profiles/qualification.py` selects these original tests,
their phase, checkpoint and prerequisites. The pytest adapter applies native
indirect parametrization and preserves the selected order. A test can execute at
several checkpoints without copying its body or inheriting another test class.

Keep shared Allure decorators and `fone_metadata` on the domain class. A method
declares its title, parameters and fields that differ from the class defaults.
Module markers select smoke or baseline in their declaring module.

Preparation checks live in `tests/support` and use `fone_support`. The profile
selects them explicitly; default framework and product collection do not include
them.

Keep complete test bodies in domain `test_*.py` files. Shared product assertion
helpers live beside their tests; `src` supplies the operations and observations
they use. This keeps expected behavior visible in the test suite and prevents
the framework package from depending on tests.

Controllers are session-scoped. The selected profile defines preparation and
state transitions; device inventory is cached per checkpoint to keep observations
consistent within it.

Run one smoke platform per invocation. Managed profiles consume an existing
lease; fo-lab performs device preparation and final baseline restoration.
Wi-Fi fixtures own their temporary APs and DUT connection state, including
cleanup watchdogs.

## Reporting boundaries

Use native Allure decorators for case names and requirement associations, and
`fone_metadata` for Engineering View fields. The generic step facade in
`runtime/steps.py` reports operations inside a case. Its reporting adapter handles
sanitization without capturing operation arguments automatically; a step title
shows only the parameters it names. Scenario files that perform several actions
return the actions they performed as the `steps` of their reply envelope, and
`Scenarios.reply` reports them as steps through `Component.replay`.

The HTML report includes product, framework and preparation outcomes. TestOps
receives product results and their referenced evidence. See
[pytest metadata](pytest-metadata.md) and [result contract](result-contract.md).
