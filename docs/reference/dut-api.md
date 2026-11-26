# DUT API, Fixtures, and Report Steps

Tests use one DUT API over a fo-lab lease or an explicit local SSH connection.
Domain operations share the run context's transport and return structured
observations. Code ownership is defined in [project architecture](architecture.md).

## DUT API

| API | Responsibility |
| --- | --- |
| `dut.lab.ready`, `dut.lab.wait_usb` | Managed readiness and leased resource access |
| `dut.firmware` | Candidate installation/readback, MCU identity and embedded tests |
| `dut.linux.identity` | Linux runtime identity |
| `dut.hardware.snapshot` | Linux device inventory at a checkpoint |
| `dut.boot` | Planned Linux reboot, MCU desktop and uptime observations |
| `dut.power.status` | MCU battery and charger diagnostics |
| `dut.compute` | CPU/RAM workloads, kernel selftests and MCU heap observations |
| `dut.storage.integrity` | UFS file write and CRC32C readback |
| `dut.workloads` | Linux workload protocol, installation, baseline and health |
| `dut.tools` | Argv builders for the bundled workload tools (`stress_ng.cpu`/`vm`, `memtester.check`, `iperf3.server`) and `ensure()`, the by-hash bundle check and delivery |
| `dut.scenarios` | Starts [scenario files](#scenario-files) on the DUT: `run(name, action, request, …)` returns the [reply envelope](#reply-envelope) and raises on a failed one, `reply(…)` judges a reply read another way, `start(…)` for listeners, `remove(…)` for files a case must not leave |
| `dut.ethernet.transfer` | Ethernet transfer in the requested direction |
| `dut.wifi.connect`, `dut.wifi.switch` | Wi-Fi connectivity observations |
| `dut.wifi.transfer_across_interruption` | Checksummed station transfers with the access point router before and after an AP-side outage, with link-down and rejoin observations |

## Fixtures

| Fixture | Provides |
| --- | --- |
| `suite` | Per-case access to the shared controller, retrying failed managed preparation |
| `dut` | Domain and platform adapters from that controller |
| `checkpoint` | Observation stage from the selected profile or `--fone-checkpoint` |
| `devices` | One cached Linux inventory per controller/checkpoint |
| `reporting` | Steps, selected attachments and secret registration |
| `wifi_aps` | Function-scoped exclusive AP controller and cleanup |
| `wifi_client` | Alias for `dut.wifi` |

Smoke preparation validates that one platform is selected and caches successful
readiness in the session controller. Failed preparation is retried by the next
case, within the explicit run budget. With `--fone-profile qualification`, `suite`
uses the qualification controller; its guard preserves phase order and acquires
the runtime actually needed by each case. Earlier testcase outcomes never gate
the next case.
Each controller exposes the shared DUT API. `wifi_aps` owns temporary router
resources; DUT connection cleanup belongs to the Wi-Fi client. fo-lab owns final
device baseline restoration for managed runs. Direct baseline access reads the
current runtime without installing or restoring an image.

## Report steps

Use `@allure.title` for a test name and `fone_metadata` for its classification.
Use steps for distinct operations inside the test, including shared assertion
helpers. The decorator lives in `fone_testing.runtime.steps`; it finds the reporting
facade in an explicit `reporting` argument or in `self.reporting`.

For example, the Linux identity test calls a shared helper from
`tests/product/firmware/assertions.py`:

```python
from fone_testing.runtime.steps import step


@step('Compare Linux build, kernel and profile with the expected runtime')
def assert_linux_identity(identity, expected, reporting):
    observed = identity.as_dict()
    reporting.attach_json('Linux identity comparison', {
        'expected': expected, 'observed': observed,
    })
    for name in ('BUILD_ID', 'kernel', 'profile'):
        assert observed[name] == expected[name]
```

The helper's call appears as a step under the current test, with the comparison
attached to it. A test can also group operations with
`with reporting.step('...'):`. Do not decorate an entire `test_*` method as one
outer step; the case already owns its name, timing and outcome.

A report is read as a scenario, so the steps of a case must describe it on
their own:

- Every test reports at least one step from its own body. A step reported by a
  fixture belongs to setup, and a cached fixture such as `devices` reports it
  for the first test of a checkpoint only.
- Every `assert` in a test body sits inside a step whose title states the
  expectation, for example `with reporting.step('Verify the RTC is within
  300 s of the system clock'):`. `require` and `require_i2c` from
  `tests/product/linux_assertions.py` report their inventory lookup as a step.
- Every public operation of a component reports a step. An operation that runs
  several commands names each of them with `with self.step('...'):`, so their
  command evidence is attached to the action it belongs to. Each command is a
  nested `Command <label>` step (`Start background command <label>` for a
  process left running) with the parameters `command`, `via`,
  `timeout_seconds` and `exit_code` (a background process has none when its
  step closes); its output stays in `<label>.log`, not in a report attachment. `command` is what runs by meaning, for example
  `stress-ng --cpu 0 --cpu-method all --verify --timeout 120s --metrics-brief`,
  `wifi.py join` for a scenario file, or `inventory.py` for a program sent as
  `python3 -c` source. `via` lists the wrappers outermost first, for example
  `ssh user@192.0.2.10, sudo, env PATH, python3`, and is absent for a command
  run as it is. The `Ssh` transport names its hop and the fixed launch
  prefixes the package builds (`sudo -n`, `env`, `unshare --mount`, `timeout`,
  `systemd-run`, `python3`); code that wraps a command another way passes
  `shown=` and `via=` to `Ssh` or `Commands`, and `script=` names a
  `python3 -c` source. `dut.scenarios` names its own wrappers this way,
  `delivery check` among them. The full command line, options and paths
  included, is the first `COMMAND` line of the log.

`tests/framework/unit/test_architecture.py` checks these three rules.

Arguments are not captured automatically. A title may name the text or numeric
parameters it needs; default values are used when the caller omits them:

```python
@step('Switch the leased DUT runtime to {state} through fo-lab')
def switch_runtime(self, state):
    ...
```

A placeholder is a plain parameter name. Objects are refused, because their text
form may contain a credential; build such a title explicitly with
`reporting.step(f'...')` from the fields that are safe to show. Register
credentials before execution and attach only the observations needed to diagnose
the check. `attach_json`, `attach_text` and `attach(name, content, mime)` use the
shared sanitizer.

A scenario file that performs several actions in one call, such as
`apps_lifecycle.py` or `linux_update.py`, records each action with its
helper's `step('...')` (`_panel.step`, `_profile_volume.step`) and returns that
journal as the `steps` of its reply envelope. `dut.scenarios` shows the journal
under the calling operation's current step before it attaches the reply
(`Component.replay`): every action appears with its outcome, and the measured
time of each action stays in the attached reply.

Pytest owns case timing and status. Measurements, controller phases and the final
qualification verdict are recorded as evidence and completion state. Keep cleanup
errors visible. Recorded provider outcomes describe what happened; resource
readiness must be established by operations, not inferred from another case's
pass/fail result.

## Scenario files

A scenario file is one session on the DUT with its own state and cleanup.
Independent scenarios get a file each; actions that share state are verbs of
one session file. The files live in `src/fone_testing/scenarios/`:

| Kind | Files | Started as |
| --- | --- | --- |
| Sessions | `wifi.py`, `network_link.py`, `profiles.py`, `user_update.py`, `media_playback.py`, `mcu_interconnect.py` | `<file>.py <action>`, for example `wifi.py join`, `wait-down`, `wait-up` and `release` |
| Product scenarios | `flipctl_ipc.py`, `flipctl_frame.py`, `apps_remove.py`, `apps_unknown.py`, `apps_lifecycle.py`, `mediabox_service.py`, sharing `_panel.py` | `<file>.py run` |
| Profile scenarios | `profile_tools_lifecycle.py`, `linux_update.py`, sharing `_profile_volume.py` | `<file>.py run` |
| [Stage scenarios](#stage-scenarios) | `health.py`, `storage.py`, `kselftest.py`, `launcher.py`, sharing `_watchdog.py` | `<file>.py <action>`, for example `health.py baseline`, `launcher.py launch cpu` |

The host never imports them: `platforms/linux/scenarios.py` is the only module
that reads that directory, domains start the files only through
`dut.scenarios`, and no host module imports `fone_testing.scenarios` or
`fone_testing.agents`. `Applications.observe(action)` and
`Profiles.observe(action)` keep their action names; the `SCENARIOS` table of
their domain module maps each action to its file.

A scenario file runs under the DUT's Python and under the host's interpreter in
tests, so it is one file that imports only the standard library and the
siblings declared for it in `SIBLINGS` of `platforms/linux/scenarios.py`; the
siblings are delivered with it. Each product scenario declares `_panel.py`,
each profile scenario `_profile_volume.py`, each stage scenario `_watchdog.py`,
and `user_update.py` declares `profiles.py` and `_profile_volume.py`. A helper
whose name starts with `_` is never started: a started name must match
`[a-z][a-z0-9_-]*`. A file reaches a helper only as `<helper>.<name>`, never
with `from <helper> import …`, so there is one module object for its state and
for a test's patch; a bound copy such as `step = _panel.step` is rejected
too. `wifi.py` and `network_link.py` belong to the
self-contained set with `inventory.py` and `user_update_control.py` and import
no sibling: the Wi-Fi rollback timer runs a copy of `wifi.py` alone, and
`network_link.py` is also sent as source to the network peer (see
[Reply envelope](#reply-envelope) for what the peer answers). No file stem may
be a standard-library module name, because the scenario directory comes first on
`sys.path` and such a file would replace the module for every scenario there;
imports are static. Unit tests load a scenario file only through
`tests/framework/fakes/scenario_loader.py` (`load`, `fresh`), which follows the
DUT's import path. `tests/framework/unit/test_architecture.py` checks these
rules.

The DUT starts a file as `python3 -B <remote>/scenarios/<file>.py`, so the
script's directory, where its siblings are, comes first on `sys.path`. Tests
start a file through the interpreter fake (`write_interpreter` in
`tests/framework/fakes/device_root.py`), which hides site-packages and this
checkout and keeps the script's directory first. CPython's `-I` is not that
start: isolated mode drops the script's directory from `sys.path` and with it
every sibling.

The action and any extra words come in argv, each matching
`[a-z][a-z0-9_-]*`; the request is one JSON value on stdin. A product or
profile scenario takes only `run`; its request carries only its inputs (a panel
`port`, a `build` and `source_build`), and any other argv or request key is
refused before the scenario starts. The reply is the last stdout line, one
[reply envelope](#reply-envelope). A listener prints the ready event
`{"event": "ready", "port": N}` before it, which is never an envelope.

### Reply envelope

Every scenario file answers with one envelope, described in
[scenario replies](result-contract.md#scenario-replies):

```text
{"status": "passed" | "failed", "value": …, "error": null | "<text>", "error_code": "<code>",
 "diagnostics": {…}, "steps": […]}
```

`error_code` appears only on a failed reply. The exit code is 0 for passed, 1
for failed and 2 for a refusal (wrong argv or request; nothing was started).
`run` returns the envelope as `Scenarios.reply` judges it:

- A reply that is no envelope, or whose exit code contradicts its status,
  raises `Failure` (`<label>: the reply is not a scenario envelope`,
  `<label>: exit N contradicts the reply status <status>`), also with
  `check=False`. So does a failed reply whose exit 2 comes without
  `error_code: refused`, or a `refused` without exit 2 (`<label>: exit N
  contradicts the reply error_code <code>`).
- The reply's `steps` are replayed under the current step, each with its
  outcome.
- With `attach=<title>` the envelope is attached once, without `value.output`
  (a launch's tool output, kept for the host's parsers in the returned
  envelope).
- A failed envelope then raises (`check=True`, the default) exactly `Failure`
  with the caller's `failure` template (`{label}` and `{error}`; default
  `'{label}: {error}'`) and the envelope as `.reply`. `errors=` maps an
  `error_code` to the caller's own exception, which is built from the reply's
  `error`, and only at exit 1: a refusal (exit 2) and an outer timeout (exit
  124) are always `Failure`. The runner holds no table of codes; each caller
  names the codes it acts on.
- Exit 124 goes with a failed envelope only when the call had an outer
  `budget`: GNU `timeout` ended the scenario, and the message reads
  `timed out after <budget> s on the DUT: <error>`.
- `check=False` returns a failed envelope instead of raising. It is only for a
  caller that records every reply before its verdict: the three Wi-Fi sites
  (`WifiClient._scenario`, `_agent` and `_exchange`) write `wifi-*.json` and
  their attachment first. `test_architecture.py` fails for any other scenario
  call whose `check` is not `True`, also one spread in with `**` from a dict
  literal, `dict(...)` or a function of the same module.

A caller takes the envelope's `value`, for example in `Applications.observe`:

```python
reply = ctx.dut.scenarios.run(
    name, 'run', {key: inputs[key] for key in keys}, label='applications-' + token, timeout=220,
    budget=180, kill_after=30, attach='Application scenario: ' + action,
    failure='Application scenario failed: {error}',
    errors={'hello_app_close_timeout': HelloAppCloseTimeout} if action == 'apps-lifecycle' else None)
return reply['value']
```

`reply(stdout, returncode, label, *, budget=None, check=True, attach=None,
failure=None, errors=None)` is the same judgement for a reply read another way:
`dut.workloads` reads a background launcher's log through it, and
`Started.result` a listener's result file.

The reserved network peer is the one reply that is no envelope. `NetworkLinks.peer`
sends `network_link.py` as source, but the lab peer answers with its own fixed
helper in the format before the envelope: one flat JSON object as the last line,
with `status: passed` (the client exchange) or no `status` (an observation), and
`{"status": "failed", "error": …}` with a non-zero exit on failure. The host reads
it with `json_reply`, fails with `Network peer helper failed: <error>` (or
`exit N`) on a non-zero exit or `status: failed`, and the transfer check compares
the peer client's own `status`. That `network_link.py` prints an envelope when a
peer does run it is harmless, and nothing relies on it.

### Adding a scenario file

A new independent scenario is a new file; a new action that shares state with
an existing session is a verb of that session's file.

1. Write `src/fone_testing/scenarios/<name>.py`. The stem matches
   `[a-z][a-z0-9_]*` and is no standard-library module name; a leading `_` is
   for helpers only.
2. When it uses a family helper, import the helper, reach it as
   `<helper>.<name>` and declare it in `SIBLINGS` of
   `platforms/linux/scenarios.py`, for example `'apps_remove': ('_panel',)`.
3. Print the envelope as the last stdout line and exit only 0, 1 or 2. With a
   helper, write the body as `scenario(request)` and end the file with
   `raise SystemExit(_panel.serve(sys.argv[1:], scenario, keys))` (or
   `_profile_volume.serve`): `serve` refuses argv other than `run`, a request
   that is not one JSON object or has a key outside `keys` (exit 2,
   `error_code: refused`) before the body runs, prints the envelope with the
   body's journal as `steps` and returns the exit code. A self-contained file
   writes the envelope in about ten lines of its own, as `media_playback.py`'s
   `main()` does: a wrong argv first (exit 2, `refused`, nothing touched), the
   body inside `try` (exit 1 with `<Type>: <text>`), a passed envelope with exit
   0, and `raise SystemExit(main())`.
4. When the file owns cleanup in its own process, the first SIGTERM must
   interrupt the body and a second must not abort the cleanup the first
   started. `serve` installs that raise-once handler: it catches SIGTERM (never
   ignores it, so cleanup children keep the default), raises `Interrupted` on the
   first signal only, reports `error_code: interrupted` when that signal landed
   in the body (one that lands in a cleanup is that cleanup's error), flushes the reply while
   it still holds the handler and restores the previous handler on return. A
   self-contained file that owns cleanup installs the same. A file whose cleanup
   runs outside its process (a timer, the host, a unit) installs none.
5. Add one domain method that names the step, calls `dut.scenarios.run` with
   `attach`, and `failure` or `errors` where it needs them, and returns the
   envelope's `value`. `MediaBoxSmoke.kodi` is the shortest:

   ```python
   @step('Control Kodi: {action}')
   def kodi(self, action):
       # As the SSH user, as before the runner: Kodi's JSON-RPC listens on loopback and needs no root.
       return self.context.dut.scenarios.run('media_playback', action, label='mediabox-kodi-' + action, timeout=35,
                                             sudo=False, attach='Kodi ' + action)['value']
   ```

6. Test the file through `scenario_loader` and the call site with
   `ScenarioShell` from `tests/framework/fakes/scenario_shell.py`, which answers
   the delivery check from the files it was given. Give it a `reply` that
   returns a full envelope: its default `{}` is no envelope and fails the parser.
7. Add the file's row to `ACTIONS` in
   `tests/framework/integration/test_scenario_standalone.py`: a known action
   and its extra words. That module copies every scenario file with its
   siblings into an empty directory, starts it through the interpreter fake with
   only that fake on `PATH` and an empty stdin, and expects one failed envelope
   with exit 1 or 2 and no traceback, for that action and an unknown one; a
   file without a row fails. It also checks the `diagnostics` keys the file
   writes against the credential pattern `SENSITIVE_KEY`. A file that owns
   cleanup also gets a one- and a two-SIGTERM test as in
   `tests/framework/integration/test_split_scenario_signals.py`, which starts
   it as a file and checks that its cleanup ran.
8. Run `tests/framework/unit/test_architecture.py`: standard-library and
   declared-sibling imports, helpers by attribute, stems, exits 0, 1 or 2, the
   `check` allow-list, the one reply parser and starts only through
   `dut.scenarios`.

### Launch options

`run(name, action, request=None, *, label, timeout, …)` returns the
[reply envelope](#reply-envelope). `timeout` bounds the SSH call on the host. Without a
request the local `ssh` gets an empty stdin, never the controller's. The first
five options add wrappers in the table's order, outermost first, each named in
`via`:

| Option | Effect |
| --- | --- |
| `sudo` | `sudo -n` before the delivery check (default). `sudo=False` runs as the SSH user, as MediaBox Kodi control does, and refuses `unit` and `private_mount`, which need root |
| `unit`, `runtime` | The lease opt-out, for work that must outlive SSH: a transient unit `systemd-run --wait --pipe --collect --unit=<unit>` with `Type=exec`, `KillMode=control-group`, `SendSIGKILL=yes`, `TimeoutStopSec=10s`, `RuntimeMaxSec=<runtime>` and the cancel fence `ExecCondition=/usr/bin/test ! -e /run/<unit>.cancelled`. The delivery check writes the request to `<remote>/scenarios/<unit>.json` (root's, 0600, never over an existing path) and the scenario gets that path as its last argument. The caller drains the unit after the call. Refused with `budget`, without a request or a runtime, and for a secret request: `secret=True`, a string of the request (key or value, decoded) equal to a registered secret, or one containing a registered secret of at least 8 characters; a value equal to the SSH user or address is exempt. `refuse_request_file(request, label, secret=False)` gives the same `ValueError` without a DUT call, so a caller that records the unit (user-update) asks it first and a refusal leaves nothing to drain or restore |
| `private_mount` | `unshare --mount --propagation private`: a mount the scenario leaves behind dies with it |
| `budget`, `kill_after` | `timeout --kill-after=<kill_after> <budget>` on the DUT, which bounds the scenario whatever happens to SSH. Both positive whole seconds, given together |
| `tools_path` | The [bundle check](#bundle-guard-and-delivery), then `env PATH=<remote>/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin` directly before `/usr/bin/python3`, named by path so `env` never finds a `python3` in the bundle. The storage and selftest stages and every launch use it. Refused with `unit`, whose request file would be written before the bundle check, and with `budget`, which would make `python3` no longer sudo's direct child |
| `args` | Extra argv words after the action |
| `shown`, `facts` | `shown` replaces the command the report step shows (the scenario's words then end `via`), as a launch shows its tools; `facts(stdout)` adds parameters to the `Command` step, as the stage lease does |
| `attach` | The report title under which the envelope is attached once, without `value.output` |
| `failure` | The message template of the `Failure` a failed envelope raises, with `{label}` and `{error}`; default `'{label}: {error}'` |
| `errors` | `{error_code: exception}`: the caller's own exception for a code, at exit 1 only |
| `check` | `True` (default): a failed envelope raises. `False` returns it, only for a caller that records every reply before its verdict (Wi-Fi) |

Without `tools_path` the interpreter is `python3 -B`, resolved through sudo's
`secure_path` (or the SSH user's `PATH` with `sudo=False`); `-B` keeps bytecode
out of the scenario directory. A value outside these rules raises `ValueError`
before any SSH call.

`start(name, action, request=None, *, label, timeout, ready, ready_seconds, sudo=True)`
is a context manager for a listener; `sudo` is as in `run`. The scenario's stdout goes to the result file
`<remote>/scenarios/<label>.<attempt>.out`; the background log carries the SSH
banner and stderr, so no reply is read from it. The host reads the result
file's last line every 0.2 s under `<label>-listener` until `ready(line)`
accepts it within `ready_seconds`; the link listeners accept only the ready
event `{"event": "ready", "port": N}`. It then yields a `Started` with `ready`,
the accepted line, and `result(wait, *, check=True, attach=None, failure=None,
errors=None)`, which waits for the scenario to end, reads and removes the result
file in one call (`<label>-result`) and returns its envelope as
[`reply`](#reply-envelope) judges it against the scenario's exit code. That
exit code is the local `ssh`'s status only while the background SSH is intact:
after a 255 (a lost connection) or a negative status (the transport's own
timer), a complete envelope is judged by the exit code its own status implies
(0 passed, 2 refused, 1 any other failure), so a Wi-Fi exchange still writes
its file; a missing or garbled reply stays a protocol error, and leaving the
context still reports the transport's own end. A
scenario that ends before it is ready fails naming its exit code and the last
line's `error`; an existing result path (exit 96) fails as well. `timeout` bounds the
local `ssh` for the whole context and should exceed the scenario's own bound:
the link listeners use 45 s against the 35 s alarm of `network_link.py`. As for
every background command, `<label>.log` is rewritten through the run's secrets
after the process ended.

`remove(name, *, label, requests=())` deletes the scenario's delivered files and
the request files of the named units under `sudo -n` in the step
`Remove the delivered scenario files from the DUT`. User-update, which owns its
profile roots, is its only caller.

`dut.scenarios` never logs, attaches or stores a request. A component that sends a
credential in a request registers it in `ctx.secrets` before its first DUT
call, as the Wi-Fi client does with every passphrase, so output that echoes it
is masked in the command log.

### Delivery check

A scenario call is one SSH call:

```text
sudo -n sh -c '<guard>' fone-scenario-check <remote>/scenarios '<sha256>  <name>.py …' '<request file or empty>' \
  [<wrappers>] python3 -B <remote>/scenarios/<name>.py <action> [<words>]
```

Before the launch and without reading stdin, the guard checks that
`<remote>/scenarios` is a directory and not a link and that every file of the
scenario and its siblings matches the host's sha256 and is not a symbolic link.
Otherwise it exits 97 and runs nothing; a refusal writes nothing to stdout, and
`sha256sum`'s reason stays on stderr. The host then uploads every one of
those files and runs the same call once more under the same label; a second 97
fails with `<label>: the scenario files are still not verified on the DUT`.
That failure, an upload that fails without losing the transport, and a 96 (the
request file already exists or could not be written, one code for both) raise
`NotLaunched` (a `Failure` from `runtime/errors.py`): the guard refused before
anything started, so user-update drains its unit but has no root to restore.
Nothing about deliveries is remembered on the host: each root of the DUT has its
own `/var/tmp`, so the first call in a root, or the first after a file changed,
delivers again. An upload writes a temporary file under `umask 077`, checks its
sha256 and renames it over the target; it refuses a linked directory or a
directory at the target. A scenario file exits only 0, 1 or 2, so it never
uses the guards' codes 95, 96 and 97: the guards exec the scenario, so a
scenario's own 97 would be delivered and run a second time, and its own 95
would deliver the tool bundle. The guard codes never reach the reply parser,
since the host recovers or refuses them first. `test_architecture.py` rejects
any other constant passed to `exit`, `sys.exit`, `os._exit`, `quit` or
`SystemExit` in a scenario file, and any other constant that a status function
returns: `main`, a helper's `serve` and the `run` a stage file hands to
`_watchdog.serve`, counting both arms of a conditional, the first item of a
returned `(code, reply)` pair and every constant the function assigns to a name
it returns. A code computed any other way is outside the rule; the behaviour
tests and the stage files' clamp to 0, 1 and 2 cover it.

### Step shape

The first call of a file in a root records the run (exit 97), one upload per
file of its closure, the file first and then its siblings, and the run again,
under the call's label; later calls are a single step. The replayed journal
follows the commands, then the attachment:

```text
Run the scenario on the DUT
  Command applications-3f2a9c1d7b4e
    command: apps_lifecycle.py run
    via: ssh user@192.0.2.10, sudo, delivery check, timeout 180s, python3
    timeout_seconds: 220
    exit_code: 97
  Command applications-3f2a9c1d7b4e
    command: upload /var/tmp/fone-nightly-<id>/scenarios/apps_lifecycle.py
    via: ssh user@192.0.2.10, verified rename
    timeout_seconds: 60
    exit_code: 0
  Command applications-3f2a9c1d7b4e
    command: upload /var/tmp/fone-nightly-<id>/scenarios/_panel.py
    via: ssh user@192.0.2.10, verified rename
    timeout_seconds: 60
    exit_code: 0
  Command applications-3f2a9c1d7b4e
    command: apps_lifecycle.py run
    via: ssh user@192.0.2.10, sudo, delivery check, timeout 180s, python3
    timeout_seconds: 220
    exit_code: 0
  Prepare a private home and a free local port for an isolated FlipCTL instance
  …
  Stop the isolated FlipCTL session and delete its private home
  Application scenario: apps-lifecycle (attachment)
```

Each product or profile file is delivered on its own first call in a root, and
the shared helper is uploaded again with it.

A unit call shows its request file in `command` and `systemd-run` in `via`, for
example `user_update.py create fone-user-update-<token>-<id>.service.json` via
`ssh …, sudo, delivery check, systemd-run, unshare --mount, python3`. A listener
is `Start background command <label>` with `via: ssh …, output > <label>.1.out,
sudo, delivery check, python3`; its delivery appears under `<label>-listener`.

### Files on the DUT

`<remote>/scenarios/` belongs to the SSH user (0700, files 0600) in each root.
Delivered scenario files stay there between calls and cases and are checked on
every call; only user-update removes its own at the end of a case. Unit request
files belong to root. A result file is removed by its final read; one left by a
case that failed before that read stays in the run's workspace, which the host
never removes, until `/var/tmp` aging on the DUT removes it. The directory is
excluded from the collected `dut-evidence.tar.gz`.

## Stage scenarios

The workload stages of a qualification run are scenario files that write the
DUT `results/` tree. Each stage has its label `dut-<stage>` and its stage file
`results/<stage>.json`:

| Stage | Scenario and action | Request keys besides `output` | Launch |
| --- | --- | --- | --- |
| `baseline` | `health.py baseline` | `replace` (true or false), `max_temp_mc` | `python3` |
| `final-check` | `health.py final-check` | `expected_boot_id` (a non-empty string without NUL, at most 128 characters), `max_temp_mc` | `python3` |
| `storage` | `storage.py ufs` | `storage_root` (absolute), `retain_reference` (true or false; only on the output filesystem), `size_mib` (1-128, default 128), `timeout` (1-60 s, default 60), `reference_name` (`.<a-z0-9->.bin`, required with `retain_reference`), `max_temp_mc` | bundle check |
| `storage-removable` | `storage.py removable` | `storage_root` (absolute), `max_temp_mc`; the stage writes 1 MiB within 60 s | bundle check, private mount |
| `storage-after-reboot` | `storage.py after-reboot` | required: `expected_boot_id`, `expected_uuid`, `expected_fsroot` (non-empty strings), `expected_sha256` (64 lowercase hex digits), `expected_inode` (a positive integer), `reference_name`; optional: `size_mib`, `timeout`, `max_temp_mc` | bundle check |
| `selftests` | `kselftest.py run` | required: `selftest_dir` (absolute, normalised); optional: `test` (one of the four selftests; without it all four run), `timeout` (1-300 s per binary, default 120), `max_temp_mc` | bundle check |
| `cpu`, `memory`, `network-server` | `launcher.py launch <stage>` | the [command plan](#command-plan) | bundle check |

`output` is the absolute, normalised `results/` directory; the host always sends
`<remote>/results`, and a directory of any other name (`/`, the workspace) is
refused. `max_temp_mc` is a positive integer or null; no host request
sets it. A request that breaks any rule, or any key a stage does not name, is
refused whole.

`STAGES` in `platforms/linux/workloads.py` maps a stage name to its scenario,
action and launch options; any other stage name is a launch of tool commands.
`Workloads._stage(name, request=…)` is the one host seam: a domain passes the
stage name and its request, never a scenario name, and `_stage` adds `output`
and calls `dut.scenarios.run` under the stage's label with the options of
`_reply_options(name)`: the attachment `DUT workload result`, the message
`Workload <stage> failed: <error>`, `load_monitoring_failed` mapped to
`LoadMonitoringFailed` for every stage and `missing_removable` to
`RemovableStorageUnavailable` for `storage-removable` only. It returns the
envelope's `value`, the stage document. `Compute.selftest`, for
example, sends `{'selftest_dir': '<remote>/tools/selftests', 'test': <binary>}`
to `selftests`; `domains/storage/operations.py` owns `STORAGE_REFERENCE`
(`.storage-reference.bin`) and sends it as `reference_name`, and the device
checks only its form. No stage runs behind an outer `timeout`: it would kill the
process that owns the stage's cleanup. Each stage bounds its own commands, and
the host's SSH timeout bounds only its wait.

### Request and reply

Every stage scenario:

- reads its request on stdin, one JSON object of at most 4096 bytes (65536 for
  a command plan) that must end within 10 s; a stop signal is honoured while it
  waits;
- runs as the direct child of `sudo`, with the stop handlers installed and the
  stdout lease armed;
- starts every command in a process group of its own and stops that group
  (TERM, 2 s grace, KILL) on a stop, a lost lease or a timeout;
- writes its stage file (a failed `baseline` over an existing one writes
  `baseline-attempt.json`, so the last baseline stays) and prints its reply
  envelope as the last stdout line (`_watchdog.print_reply`): `value` is the
  stage document, a launch's attempted commands are the envelope's `steps`, and
  the lease is `diagnostics.lease`. The envelope is `passed` exactly when the
  stage's `status` is `pass`; otherwise its `error` is the stage's error (or
  `Stage ended with status <status>` when the stage has none), and
  the stage statuses `refused`, `interrupted`, `timeout`, `missing_dependency`
  and `missing_removable` are its `error_code`. A failed telemetry monitor takes
  precedence: `error_code: load_monitoring_failed` with the monitor's error,
  whatever status it led to. `error` and `fail` carry no code.

A monitored stage (`storage`, `storage-removable`, `selftests` and every
monitored launch) requires a passed `baseline` with the same boot id and samples
temperature and CPU frequency into `telemetry.csv` every 5 s. Every stage that
writes `results/`, `baseline` excepted, moves its previous attempt's files into
`history/<stage>-<ns>/` before it runs ([History rotation](#history-rotation));
a plain launch (`monitored: false`) writes nothing there and rotates nothing. A refused request exits
2 with `status: refused` (`error_code: refused`), writes nothing and starts nothing. Otherwise the stage exits 0 when it passed and 1 for any other
status, `missing_removable` included, which the host reports as a skipped
removable case. A stage never exits 255, which the host reads as a lost SSH
connection, or a guard's code 95, 96 or 97.

`selftests` keeps one attempt file per binary under `selftest-attempts/`; the
aggregate `selftests.json` passes only once every binary passed, so a binary
that was not run keeps it incomplete. An aggregate that is not a readable JSON
object is kept as it is: the attempt fails with `error` before its binary runs
and writes only its attempt file.

`storage-removable` runs in a private mount namespace. Without a `storage_root`
it looks for one unambiguous SD filesystem; one that is not mounted it mounts
itself (`rw,nosuid,nodev,noexec`) on a fresh `fone-nightly-sd-*` directory. That
mount is unmounted on every path, a stop or a lost lease included: the `umount`
ignores the stop flag and is bounded only by its own 15 s. Its scratch directory
lives on the card and is removed before the `umount`. The mountpoint is removed
only with `rmdir`, never recursively: `rmdir` fails on a directory that is still
a mountpoint or not empty, so a card still mounted there is never descended
into. When the `umount` fails, or leaves files behind, the stage ends with an
error naming the mountpoint, which stays in place with the card's files.

`tests/framework/unit/test_stage_services.py` holds the per-stage table of
these services (baseline gate, monitor, history rotation, group kill, stage
file and the statuses the host maps) and checks every row on the scenario files.

### Shared stage services

`scenarios/_watchdog.py` holds what the stages share: the stop flag and its
signal handlers, the stdout lease, the telemetry `Monitor`, `run_command` and
the group kill, the baseline gate, history rotation, the bounded request read
and `run_stage`, which runs a stage body and writes its stage file. It is
delivered with every stage scenario and never started itself. A stage reaches it
only as `_watchdog.<name>`, never with `from _watchdog import …`: a bound copy
of `lease_armed` or `SAMPLE_SECONDS` would miss the module's own updates and a
test's patches, and a disarmed lease would leave a load running after its SSH
session is gone. `tests/framework/unit/test_architecture.py` checks this rule.

### File ownership

`_watchdog.STAGE_FILES` names, by exact name, the files each stage owns at the
top of `results/`; `<i>` stands for a decimal index:

| Stage | Owned files |
| --- | --- |
| `final-check` | `final-check.json`, `final-dmesg.log`, `new-dmesg.log`, `kernel-events.json`, `network-counters-final.json` |
| `storage` | `storage.json`, `storage.log`, `storage-fio.json`, `storage-findmnt.log`, `storage-lsblk-<i>.log`, `storage-sha256.log` |
| `storage-removable` | `storage-removable.json`, `storage-removable.log`, `storage-removable-fio.json`, `storage-removable-findmnt.log`, `storage-removable-lsblk-<i>.log`, `storage-removable-mount.log`, `storage-removable-unmount.log` |
| `storage-after-reboot` | `storage-after-reboot.json`, `storage-after-reboot-findmnt.log`, `storage-after-reboot-sha256.log`, `storage-after-reboot-checksum.json` |
| `selftests` | `selftests.json` |
| `cpu` | `cpu.json`, `cpu.log` |
| `memory` | `memory.json`, `memory.log`, `memory-stress.log`, `memory-stress.json` |
| `network-server` | `network-server.json`, `network-server.log` |

No stage owns `baseline*` (baseline keeps its own history), `telemetry.csv`
(every monitored stage appends to it), `selftest-<name>.log` and
`selftest-attempts/` (kept across attempts), `history/` or the retained
`.storage-reference.bin`. The three storage stages share the prefix `storage`
and still own disjoint files. History rotation moves exactly these files, and a
launch plan may write no others.
`tests/framework/unit/test_stage_files.py::test_stage_file_table_owns_each_name_once`
checks that every name has one owner.

### History rotation

A stage that finds its `<stage>.json` from an earlier attempt first creates
`history/<stage>-<ns>/` and moves its own files of that attempt there (a rename
inside `results/`, never a copy), then runs. A new attempt that fails early
therefore leaves only its own stage file at the top, never a stale log of the
last one. The rotation runs inside the stage, so a rotation that fails (a file
named `history`, say) is the stage's `error` reply with its stage file.
`selftests` reads the previous aggregate `selftests.json` before the rotation
moves it, so an attempt still joins the earlier ones. `baseline` does not
rotate: `replace` copies the last baseline into `history/<ns>/` and a failed
re-baseline writes `baseline-attempt.json`.

### Output directory

Every stage that writes first checks its output with `prepare_output`. The
workspace (the parent of `results/`) and `results/` must be real directories (by
`lstat`, so a symbolic link is refused), not writable by others and owned by
root, the invoking user or `SUDO_UID`; a group-writable workspace is accepted,
because the lab user creates it under the lab umask. `results/` is created with
`mkdir` mode 0755, never with its parents, and an existing one is accepted. A
refused directory ends the stage with an `error` reply naming the broken rule
(`does not exist`, `is not a directory (a symbolic link is refused)`, `is
writable by others`, `belongs to uid N`) and exit 1, and nothing is written, no
stage file either. A plain launch (`monitored: false`) writes nothing under
`results/` and skips the check.

### Stop flag and lease

In every stage scenario SIGTERM, SIGINT and SIGHUP only set a stop flag. The
running command's process group is then sent TERM within 0.1 s; a group still
present after the 2 s grace gets KILL, one already gone gets nothing (its pid
may name another group by then). The stage ends `interrupted` with `Runner
interrupted by signal <n>`.

The request is read from stdin in 0.1 s slices, so a stop is not deferred while
the stream stays open: a stop during the read ends the stage `interrupted`
(exit 1, nothing written), and a request whose stream is still open after 10 s
(`REQUEST_SECONDS`) is refused (exit 2).
When stdout is a pipe or socket, as under SSH, the lease is armed: once its
reader is gone, the group is stopped the same way and the stage ends
`interrupted` with `Controller connection lost: the stdout reader is gone`. The
stage file is still written. Every reply envelope, a refusal included, carries
`diagnostics.lease: {state: armed|off, stdout: fifo|socket|file|tty|other}`; it
never appears in the stage document or in a file under `results/`. A lease that is `off` leaves the load
bounded only by its wall clock.

### Bundle guard and delivery

A stage on the tool bundle is one SSH call with two guards:

```text
sudo -n sh -c '<scenario guard>' fone-scenario-check <remote>/scenarios '<sha256>  <name>.py …' '' \
  [unshare --mount --propagation private] \
  sh -c '<bundle check>' fone-bundle-check <remote> <sha256 of host tools/SHA256SUMS> \
  env PATH=<remote>/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin /usr/bin/python3 -B <remote>/scenarios/<name>.py <action> [<stage>]
```

The [delivery check](#delivery-check) answers first: exit 97 when the scenario
file or `_watchdog.py` is absent or stale. It execs the bundle check, which runs
before the bundle's `bin/` is on `PATH`: it compares `tools/SHA256SUMS` with the
host digest, checks every file the list names and checks that `tools/bin/` holds
no entry the list does not name (hidden entries and links included), since
`bin/` comes first on the stage's `PATH`. When the bundle is absent or differs it
exits 95 and runs nothing, with nothing on stdout. Otherwise it execs `env`,
which execs the system interpreter `/usr/bin/python3`, named by path so `env` never looks `python3` up
in the bundle's `bin/`. Every link is an `exec`, so `python3` stays sudo's direct
child, and neither check reads stdin, so the stage gets its request on the same
stdin.

The host recovers each code at most once per call, under the same label: after a
97 it uploads the scenario file and its siblings, after a 95 it calls
`dut.tools.ensure()`, then it runs the same call once more. A stage in a root
that has neither its scenario files nor the bundle therefore answers 97, then
95, then runs. A second 97 or 95 raises
`NotLaunched` with `<label>: the scenario files are still not verified on the
DUT` or `<label>: the workload bundle is still not verified on the DUT`: the
guards refused before anything started. The codes 95, 96 and 97 are reserved
for the guards. The whole bundle is hashed on every call. `baseline` and
`final-check` use no tool and run `python3 -B` behind the delivery check alone.

`ensure()` checks by hash on every call and uploads nothing when the bundle
verifies. Otherwise it packs the host's `tools/` directory, extracts it on the
DUT, checks `sudo -n`, the checksums and the tool versions, including the
`memtester version` line, and checks the hash again. The tool tar carries only
`tools/`; the scenario files are uploaded on their own after a 97.
`dut.workloads.install()` is the explicit preparation step and calls it. A run
without a workload bundle (`--nightly-tools-dir`) fails before any SSH call.

What remains: the guards check the files once, before `exec`, and the owner of
the remote directory (who has passwordless sudo) could change them in between.

### Step shape

A stage step shows the scenario's action; a launch shows the tool commands, and
the launcher ends `via`:

```text
Command dut-baseline
  command: health.py baseline
  via: ssh user@192.0.2.10, sudo, delivery check, python3
  timeout_seconds: 90
  exit_code: 0
  lease: armed (fifo)

Command dut-storage-removable
  command: storage.py removable
  via: ssh user@192.0.2.10, sudo, delivery check, unshare --mount, bundle check, env PATH, python3
  timeout_seconds: 105
  exit_code: 0
  lease: armed (fifo)

Command dut-cpu
  command: stress-ng --cpu 0 --cpu-method all --verify --timeout 120s --metrics-brief
  via: ssh user@192.0.2.10, sudo, delivery check, bundle check, env PATH, python3, launcher.py launch cpu
  timeout_seconds: 160
  exit_code: 0
  lease: armed (fifo)
stress-ng --cpu 0 --cpu-method all --verify --timeout 120s --metrics-brief    passed

Command dut-memory
  command: stress-ng --vm 2 --vm-bytes 512M --vm-keep --vm-method all --verify --abort --timeout 45s --metrics-brief
           memtester 16M 1
  via: ssh user@192.0.2.10, sudo, delivery check, bundle check, env PATH, python3, launcher.py launch memory
  timeout_seconds: 90
  exit_code: 0
  lease: armed (fifo)
stress-ng --vm 2 --vm-bytes 512M --vm-keep --vm-method all --verify --abort --timeout 45s --metrics-brief    passed
memtester 16M 1    passed
Verify the complete memtester pass on the host

Start the iperf3 server on the DUT
  Start background command network-server-forward
    command: iperf3 --server --one-off --bind 192.0.2.10 --port 5207 --json
    via: ssh user@192.0.2.10, sudo, delivery check, bundle check, env PATH, python3, launcher.py launch network-server
    timeout_seconds: 100
...
Wait for the iperf3 server on the DUT to finish successfully
  iperf3 --server --one-off --bind 192.0.2.10 --port 5207 --json    passed
  Launcher lease: armed (fifo)
```

The first stage in a root records the refused runs and the deliveries under the
same `Command dut-<stage>` label first. Each replayed command step follows its
`Command` step and carries the outcome the launcher recorded, also when the
stage fails. The `lease` parameter (`armed (<stdout>)` or `off (<stdout>)`) is
on every `Command dut-<stage>` step. A background stage's start step closes
before the reply exists, so its lease is the separate step `Launcher lease: …`.
A background stage the guards refused delivers under its own label too, and
its second start rewrites `<label>.log`: the log keeps only that start, while
the refused start and the uploads stay as report steps. A separate delivery
label would add a command label and a log file.
The `DUT workload result` attachment is the reply envelope without
`value.output`, attached once after the replayed steps, also for a failed
stage; a background stage's `Launcher lease` step follows it. A bundle
check outside a stage is the step `Command dut-tools-preflight` with
`command: sha256sum --check SHA256SUMS` and `via: ssh …, bundle check`; the
delivery of the bundle is `Pack the workload tools`, `Upload and extract the
tools on the DUT`, `Verify passwordless sudo on the DUT` and `Verify tool
checksums and versions on the DUT`.

## Workload tools

The host builds every workload tool command and checks its limits; the DUT
launcher runs a plan of commands and knows no tool. The builders of `dut.tools`
live in `src/fone_testing/platforms/linux/tools.py`:

| Builder | Command | Bound |
| --- | --- | --- |
| `stress_ng.cpu(seconds=120)` | `stress-ng --cpu 0 --cpu-method all --verify --timeout <seconds>s --metrics-brief` | `seconds` + 30 s; `seconds` is an int 1-120 |
| `stress_ng.vm()` | `stress-ng --vm 2 --vm-bytes 512M --vm-keep --vm-method all --verify --abort --timeout 45s --metrics-brief`, log `memory-stress.log`, result `memory-stress.json` | 50 s |
| `memtester.check('16M', 1)` | `memtester 16M 1` without `MEMTESTER_TEST_MASK` in its environment; its log is returned to the host | the rest of the stage budget |
| `iperf3.server(bind, port=5207, seconds=100)` | `iperf3 --server --one-off --bind <address> --port <port> --json`; its log is returned, and the launcher announces the listening port | `seconds`, an int 1-180 |

A value outside these limits raises `ValueError` before any SSH call. The
builders return command dictionaries; they are not components and report no
step. `tests/framework/unit/test_architecture.py` checks that no other module
names `stress-ng`, `memtester` or `--one-off` (the bundle builder lists the
tools it copies).

### Adding a tool

1. Copy the tool into the bundle in
   [the builder](../../src/fone_testing/infrastructure/builds/workloads.py) and
   add its version check to `Tools.ensure()`.
2. Add a builder class to `platforms/linux/tools.py` that checks every argument
   and returns `{'argv': [...], 'timeout_seconds': ...}` plus the command fields
   below it needs, and attach it in `Tools.__init__`.
3. In the domain operation, build the command first, then run it with
   `dut.workloads._stage('<stage>', commands=[...])` (foreground) or
   `dut.workloads._background('<stage>', [...], label=..., timeout=...)` (a
   server that must be ready before the host continues). `_stage` returns the
   stage document, the envelope's `value`; `_background` yields a
   `ServerStage` whose `result(timeout)` returns it. When the tool's output is the verdict, set
   `return_output`, pass `host_verdict='<name>'` and judge the returned
   `output` (`{<log name>: <text>}`) in a host step.
4. Add the tool's name to `test_only_the_tools_layer_names_the_moved_workload_tools`
   in `tests/framework/unit/test_architecture.py`, so no other module names it.

The stage name of a plan names its stage file `results/<stage>.json`, its
history rotation and its telemetry rows, so the launcher runs only the stages of
its allow-list `LAUNCH_STAGES`: `cpu`, `memory` and `network-server`; any other
name is refused. A new tool that reuses one of these stages needs no launcher
change as long as its files fit the stage's entry in `_watchdog.STAGE_FILES`. A
new launch stage, or a new file of an existing one, is the extension point: an
entry in `LAUNCH_STAGES` in `scenarios/launcher.py` and its exact file names in
`_watchdog.STAGE_FILES` ([File ownership](#file-ownership));
`test_stage_file_table_owns_each_name_once` checks that no name has two owners,
and `test_stage_services.py` fails until the new stage has its row. Every
command writes its own log, and every `log`/`result` name must be one the stage
owns, so the table bounds a plan below `MAX_COMMANDS` (8): `cpu` and
`network-server` take one command, `memory` two (`memory.log` and
`memory-stress.log`, with `memory-stress.json` as a result).

### Command plan

`command_plan()` in `platforms/linux/workloads.py` is the one place the plan is
built. The host sends it with `output` (`<remote>/results`) as one JSON object
on the stdin of `launcher.py launch <stage>`:

| Plan field | Meaning |
| --- | --- |
| `monitored` | `true` (all tools of this milestone): baseline gate, telemetry, history rotation and the stage file. `false` is a plain run that writes nothing under `results/` |
| `budget_seconds` | One budget shared by all commands; a command whose `timeout_seconds` is null gets the remainder. Written to the stage file |
| `max_temp_mc` | Thermal limit for the monitor in millidegrees C, or null. No profile sets it. It is the only thermal limit of a launch |
| `host_verdict` | Name of the host-side verdict (`memtester`, `iperf3-server`), copied into the stage file |
| `commands` | 1-8 commands, run in order; the first failure ends the stage |

| Command field | Meaning |
| --- | --- |
| `argv` | Non-empty list of strings, each at most 4096 characters without NUL; resolved through the bundle's `PATH` |
| `timeout_seconds` | The command's bound; null only inside a `budget_seconds` |
| `log` | Output file, default `<stage>.log`; a `.log` file the stage owns in `_watchdog.STAGE_FILES` |
| `result` | Optional file for the command's own result document; a `.json` file the stage owns in `_watchdog.STAGE_FILES`, never `<stage>.json`, which is the launcher's stage file. No two `log`/`result` names of one plan may be equal, so two commands that both write the default log are refused |
| `env`, `unset_env`, `cwd` | Environment additions, variables to remove (names matching `[A-Za-z_][A-Za-z0-9_]*`, values without NUL), an absolute working directory |
| `return_output` | Return the log in the reply envelope's `value.output` (`{<log name>: <text>}`). All returned logs together are capped at 262144 bytes; a cut reply carries `value.truncated: true`, and the host fails the case |
| `ready_tcp_port` | Once a listening socket on this local port appears while the command runs, print the ready event `{"event": "ready", "port": N}` on stdout before the reply. A port that already listens before the command starts fails the stage with `error` (`TCP port N already listens before <argv[0]> starts`) and nothing starts; a port seen only after the command ended announces nothing |

The launcher refuses the whole plan when any key or value breaks these rules,
when the plan exceeds 65536 bytes, when it is not one UTF-8 JSON object (too
deep a nesting and over-long integers included) or when its total bound
exceeds 600 s: the reply envelope is failed with `error_code: refused`, the
exit code is 2, no file is written and nothing starts. Each command runs in its
own process group. The reply is the last stdout line, an envelope whose `value`
is the stage file's fields plus `output` and `truncated` when present, whose
`steps` are the attempted commands (one each, titled by its command line, with
its outcome) and whose `diagnostics.lease` is the lease.

The launcher exits 0 when the stage passed, 1 for any other stage status and 2
for a refusal or a usage error (anything but `launch <stage>`). A tool that
exits 255 or a guard's code fails the stage with exit 1.

A background server is ready when its launcher prints the ready line, which it
does only while the server command runs; a launcher that printed it and has
already ended still counts as ready. The host polls `<label>.log` every 0.1 s
for at most 10 s (`READY_SECONDS`), both guards included. A launcher that ends
before the line is judged like a foreground stage, through `dut.scenarios.reply`
with the same options: its reply's steps are replayed, a monitoring failure
raises `LoadMonitoringFailed` (so the `workloads-safe` prerequisite fails), and
a failed stage raises `Workload <stage> failed: <error>`. Without an envelope,
or with a passing one, it fails with `<label>: the server exited before it was
ready`. A ready server's final reply is read from `<label>.log` the same way by
`ServerStage.result`, which returns the envelope's `value` with `output` and
`truncated` for the host's iperf3 parser. A guard's 97 or 95
is recovered as for a foreground stage and the server is started once more.
Leaving the operation ends the local `ssh`, and the lease stops the server on
the DUT; the plan's 100 s bound covers a silent link.
