# Device access and product tests

Device clients perform requested IO and return observations. Product tests choose
the sequence, expected values, success conditions and verdict. Tests also own the
standalone programs used to run an atomic scenario on the DUT.

## Follow an operation

`dut.mcu.uptime()` is defined in `platforms/mcu/client.py`. Its constructor takes
the MCU console (`Lab`) explicitly and a typed `DeviceResources` for deadlines,
connection state and command evidence. It sends `uptime` through the console and
decodes the response with `platforms/mcu/boot_response.py`.

```python
class Mcu:
    def __init__(self, console: Lab, resources: DeviceResources):
        self.console = console
        self.resources = resources

    def uptime(self, checkpoint: str = 'before') -> int:
        return self._read('uptime', boot_response.uptime, checkpoint=checkpoint)
```

`_read` is private to this client. Other adapters call named public operations.
`Dut` declares concrete client types and assembles their dependencies in
`runtime/dut.py`. Clients do not look up each other through a run context.

Tests import public types from `fone_testing.sdk`. The `dut` fixture exposes
`mcu`, `linux` and `flipctl`. Linux owns its storage, network, profile and workload
clients. The separate `lab` fixture controls the leased bench; `environment`
provides connection resources, output, budget and reporting. Neither client
constructors nor imports perform device IO.

`DeviceResources` declares mutable transport state, artifact paths, deadlines and
reporting access. It contains no product expectations or device service locator.
Shared availability is represented by `interrupted`, `cleanup_active` and
`quarantined`. Scenario objects, pending update writers and recovery receipts
belong to the test-owned session; resources keep no reference to that session.
Command dispatch checks availability even when a test retained an earlier SDK
client. Ordinary commands, transfers and background starts are blocked after
interruption or quarantine. Known owner cleanup uses `purpose='cleanup'` or a
bounded `cleanup_access(resources)` scope; evidence reads use `purpose='diagnostic'`.
Commands explicitly marked `purpose='cleanup'` keep their own bounded timeout
after the run deadline expires. They never extend the run's operation budget.
Background commands check that budget before starting and have a lifetime timer.
On POSIX hosts, timeout and owner cleanup stop the whole process group. A body
error stays primary when a background timeout occurs during its cleanup.
`RunContext` owns a separate `resources: DeviceResources` instance and passes
that instance to `Dut`. It does not inherit from the resources and has no
forwarding properties. Candidates, expectations and arguments stay on the run
coordinator. Device adapters have no reference back to it. `Suite` adds
qualification lifecycle and evidence completion. The `dut` fixture declares
its concrete return type, and profile sessions declare the resource/client types
they accept and yield.

Qualification policy is data in `tests/profiles/qualification.py`.
The same file owns qualification timeouts, admission reserves and the workflow
cutoff. Root test configuration supplies timeout defaults; the workflow entry
point supplies its budget policy explicitly. The executor records admission
budgets by phase without naming particular product workloads.
Product workload settings live in `tests/linux/workloads/workload_parameters.py`. Tests
use them for explicit client arguments; preparation ships the same module beside
the standalone workload program. Root test configuration supplies the parameters
and their stable reporting identity to the coordinator. `execution` does not
select product workload defaults.
`runtime/workload.py` computes the shared identity without importing a report
renderer. Ethernet stream count is part of the selected workload parameters.
`Selection.stop_on_failure` identifies required preparation;
`Selection.optional_resources` identifies resources that may be absent. The
executor handles those declarations without matching testcase paths, phase names
or SD-specific exceptions. A case can declare `fone_requires_option` for an
explicit smoke input. MCU unit preparation is an explicit test-owned action.

## Responsibilities

Shared functions live with the data or operation they own. JSON publication IO
belongs to `reporting/evidence/files.py`: bounded reads, strict parsing and atomic
writes. `sanitize.py` owns redaction and native-record validation. Small trusted
controller state uses `runtime/artifacts.py`; it is not an evidence reader.
Protocol parsers stay beside their client; scenario and assertion helpers stay
under `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e`. Import the owning module directly instead of reaching it
through another scenario's imports. A generic `utils` module is not a public API.

| Area | Owns |
| --- | --- |
| `infrastructure/transports` | Bounded commands, SSH, transfers, redaction and raw command evidence |
| `infrastructure/lab` | Calls to fo-lab and access to the leased console and devices |
| `platforms/mcu` | Named MCU commands and protocol decoders |
| `platforms/linux` | Host-side Linux, Flipctl and Kodi clients; storage, networking, profiles, helpers and workloads |
| `platforms/linux/remote` | Standalone device IO and protocols executed on ONE |
| `infrastructure/equipment` | MikroTik and HDMI analyzer IO |
| `infrastructure/builds` | Candidate discovery, artifact downloads and workload packaging |
| `runtime` | Typed connection resources and assembly of concrete clients |
| `reporting` | Presentation, journal rendering, sanitization and export |
| `execution`, `pytest_plugin` | Collection, run budgets, readiness and completion accounting |
| `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e` | Scenarios, test stimuli, expected values, assertions and case metadata |
| `tests/profiles` | Ordered selections, checkpoints, runtime and admission budgets |
| `tests/preparation` | Explicit preparation steps, installation and lease-bound receipts |
| `tests/fixtures` | Resource factories, observations and baseline lifetimes |

Clients report connection, protocol and cleanup errors as operation errors. A
workload reply with a failed verification remains an observation for the test to
assert. Ownership checks, bounded execution, writer shutdown and cleanup remain
part of resource management.

Linux clients send the modules in `platforms/linux/remote` over SSH or upload
them as support files beside a test-owned scenario. These modules use only the
Python standard library, so ONE does not need the framework installed. They own
device IO and protocol decoding; scenario steps and acceptance assertions stay
in `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e`. `LINUX_REMOTE_ROOT` in `runtime/paths.py` locates their source.

## Visible test sequences

MCU tests use `dut.mcu` for identity, heap, desktop, uptime, power and diagnostics.
The former Boot/Compute/Power forwarding clients are removed. CPU and RAM tools
are Linux workload operations under `dut.linux.workloads`.

Linux exposes `request_reboot()`. `tests/linux/boot/actions.py` owns waiting for
a changed boot ID; recovery tests verify the returned image and observations.
The Linux client does not choose an expected build or architecture.

`tests/fixtures/candidate.py` supplies candidate preparation and identity guards.
`tests/fixtures/profiles.py` and `tests/fixtures/user_update.py` provide the corresponding
scenario resource factories. Tests call `verify_selected_candidate()` explicitly before mutations;
phase names never trigger extra identity checks.
Live profile and update sequences live in `tests/linux/profiles/session.py`
and `tests/e2e/user_update/session.py`, alongside their standalone DUT probes. These sessions
retain the original root, private host keys and ownership records, and finalize
their resources after failed assertions or interruption.
Their probes import bounded commands, private Btrfs mounts, catalog reads and
stock installation from the standalone SDK module `platforms/linux/remote/profiles.py`.
The probe and its SDK support files are delivered together after each profile
handover. Kodi playback uses the same `platforms/linux/remote/kodi_rpc.py` protocol as the
host SDK client.

Application and profile-tool scenarios use test-owned `agent.py` files through
`dut.linux.helpers.run`. The runner uploads, invokes and removes the source, then
returns its reply and process exit code. Journal rendering is in
`reporting/journal.py`, called by the test's result helper.
The helper runner owns the reply attachment; the profile session does not attach
the same reply a second time. Measured values and diagnostic findings have separate
attachments without repeating the diagnostic payload.

`dut.flipctl` exposes desktop IPC, frame observations and app/input operations.
Its standalone protocol client is also shipped beside the test-owned atomic
application scenarios; protocol code has one implementation. The frame client
returns the received region; the product test checks full-panel dimensions and
visible content.

`dut.linux.kodi` supplies Kodi JSON-RPC; `lab.hdmi_analyzer()` owns the leased
analyzer's connection and transcript. The playback
clip, readiness condition, play/pause/resume sequence and comparisons live in
`tests/e2e/mediabox`. Tests explicitly configure the analyzer before use.

## Baselines and cleanup

`tests/fixtures/workloads.py` stores the original Linux identity, workload baseline,
retained UFS observation and planned reboot observation. The preparation, write
and reboot steps run explicitly in their owning tests. Consumer fixtures only
read the facts; they never create missing observations. Continuity and
persistence checks never create a late baseline to replace missing evidence.
The storage adapter implements removal of its retained file. The test-owned
`retained_ufs_storage` fixture owns its lifetime and finalizes before controller
collection, including when a scenario fails or is interrupted. The persistence
test releases the file after its read; fixture teardown is the fallback.
Resource owners declare remote evidence exclusions, so the runner has no UFS
filename or storage cleanup call.

Managed qualification and smoke cases check the leased `dut0` crash flag
at setup, after the test body and after finalizers. Foreground SSH commands
and transfers also check during waits, at most one second apart. An MCU
fault fails the case and leaves cleanup and diagnostics available. The next
case can run after a verified in-lease reboot and a matching host acknowledgement.
Attachments identify the fault by lease, session and event ID.
Older flags fall back to the channel, timestamp and text. A missing or
unverified stack does not cancel the failure. See the [implementation and
rollout plan](../automation/mcu-crash-plan.md).

A complete qualification ends with `tests/e2e/test_console.py`, which reads
the leased console evidence and asserts that no critical fault occurred. The
runner collects and sanitizes evidence independently of that product verdict.
This test explicitly registers its assertion with `after_teardown`. The callback
runs after fixture finalizers and controller collection, while the same native
pytest/Allure case is still open. A late fault fails that case and qualification;
the generic lifecycle adapter contains no console-fault criterion.

`tests/fixtures/mcu.py` separates standalone, Linux-online and smoke continuity.
Smoke tests explicitly open the interval before their MCU actions. A failed capture remains
unavailable; other reachable diagnostics remain independent. MCU logs are
optional evidence, attempted once per checkpoint.

User-update finalization drains tracked writers before handover or deletion,
uses pinned host keys, restores the exact original root and quarantines the
shared run when shutdown or cleanup cannot be confirmed. Managed fo-lab teardown
continues to own the final stand baseline restoration.

## External contracts

Keep the fo CLI, lease variables, installed MikroTik resources, artifact manifests,
workflow inputs and result receipts consistent with their owning services.
TestOps classification comes from case metadata rather than client names.

### Recovery programs and local process ownership

The pytest adapter owns qualification state in `pytest_plugin/qualification_state.py`.
`Lab.console_probe` owns UART authentication, bounded delivery and receipt framing.
Recovery sources expose a named `probe(request)` function and receive JSON data;
they do not communicate through an implicit global variable or source rewriting.
`platforms/linux/remote/network_recovery.py` owns managed-interface selection.

The command transport owns each local POSIX process group, including descendants
after the leader exits. Foreground, transfer and background commands use the same
bounded stop mechanism. This does not replace remote helper ownership of systemd
units or remote writers. Owner cleanup uses an explicit finite timeout independent
of the run deadline. A secondary cleanup failure is retained alongside the primary
operation failure.
