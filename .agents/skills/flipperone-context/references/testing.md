# System tests and the fo-lab service

Two repositories split this area:

- `flipperone-system-testing` owns product checks, the Python test framework,
  execution profiles and reporting. Its documentation index is
  `docs/README.md`; the source layout and dependency rules are in
  `docs/reference/architecture.md`.
- `flipperone-github-runner` contains **fo-lab**: the service that owns the
  pool of devices under test (DUTs), leases, GitHub runner slots, job
  containers, DUT control, firmware preparation, post-job restore and evidence
  capture. It also ships the `fo` client used inside jobs, the shared job
  images and the offline tools. Its default branch is `dev`. Start from
  `README.md` and `docs/architecture.md`.

Product tests never drive the hardware pool themselves: a managed run consumes
an existing fo-lab lease, and fo-lab owns the final restore of the device.
This is deliberate. A job container runs code from other people's pull
requests, the restore has to survive the test, and the pool is shared.

Paths below are relative to the root of the named repository.

How to get a device, how a lab is built, how to see its status, queue and
captured logs, and what may be done there without its owner is in
[the stand](stand.md).

## Who owns the symptom

| Symptom or change | Look in |
|---|---|
| Queueing, place states, quarantine | fo-lab `fo_lab/pool.py`, `lab.py`, `devices/probe.py` |
| Leftover container or lease, job cancellation, shutdown | fo-lab `fo_lab/jobs.py`, `docker.py`, `slots.py`; `tests/test_lifecycle.py`, `tests/test_signals.py` |
| Runner slot, what a job container may request | fo-lab `hook/index.js`, `fo_lab/policy.py`, `slots.py`, `github.py` |
| MCU or Linux readiness, CPU console and login | fo-lab `fo_lab/devices/control.py`, `console.py`, `probe.py` |
| Writing a UF2, A/B layout, NVM, Linux install and recovery | fo-lab `fo_lab/preparation.py`, `fo_lab/programmers/`; `docs/dut-preparation.md` |
| UART capture, device ownership by USB port, USB host recovery | fo-lab `fo_lab/telemetry.py`, `udev.py`, `devices/usb_host.py`; `docs/logging.md` |
| Status, metrics, notifications | fo-lab `fo_lab/monitoring.py`, `metrics_gateway.py`, `notifications.py`, `slack_app/`; read-only, they never control hardware |
| Proving the infrastructure itself works | fo-lab `acceptance/`, `tests/acceptance/`, `.github/workflows/`; `docs/runner-acceptance.md` |
| The `fo` client, job images, offline tools | fo-lab `images/job/`, `fo_lab/offline.py`; `docs/job-images.md`, `docs/offline-tools.md` |
| A product check, its assertion or its metadata | system-testing `tests/product/<domain>/` |
| A reusable device operation or parser | system-testing `src/fone_testing/domains/`, `platforms/` |
| Programs that run on the DUT | system-testing `src/fone_testing/agents/linux/` |
| Lease access, `fo` command lines, external equipment | system-testing `src/fone_testing/infrastructure/{lab,equipment,transports}/` |
| Which tests a run selects, phase order, checkpoints | system-testing `tests/profiles/`, `src/fone_testing/execution/`; `docs/automation/runs.md` |
| Choosing the candidate build | system-testing `src/fone_testing/domains/firmware/candidates.py`, `tools/resolve_candidate.py` |
| Allure, evidence, TestOps export | system-testing `src/fone_testing/reporting/`; `docs/automation/reports.md`, `docs/reference/{result-contract,testops}.md` |
| Workflow entry points | system-testing `.github/workflows/`, `tools/` |

## fo-lab contracts that are easy to mix up

- **There is no manual lease.** A lease is the job itself: the workflow
  declares what it needs in `container.env` (`FO_DUTS`, `FO_TAGS`, `FO_UARTS`,
  `FO_USB`, `FO_WAIT`) and fo-lab creates the job container. Jobs without
  `container:` are refused, as are services, volumes, ports, container actions
  and images or repositories outside the allowlist.
- **Waiting for a device happens inside "Initialize containers".** GitHub
  shows the job as running, the wait counts against `timeout-minutes`, and the
  reason is visible only in the job log (`position N in the queue`). A job that
  waits longer than the queue limit is cancelled with `did not become free
  within …`: that message means two runs collided on one device, not that the
  device is broken. When every matching place is quarantined and automatic
  retry is off, the job fails immediately, before any test runs.
- **Three different states.** Pool state (`provisioning`, `free`, `leased`,
  `checking`, `quarantine`) controls allocation. The backend `mode` is the last
  completed managed transition. `observed_usb` is only an observation of the
  DUT connector. None of them implies another.
- **`FO_STATE` / `fo state` select readiness, not cleanup.** `mcu` checks that
  the MCU CLI answers and leaves CPU power alone; `mcu-standalone` shuts Linux
  down and stops the CPU app; `linux` checks MCU, boot, address and SSH;
  `integration` is an alias of the `linux` readiness.
- **`fo state` is not passive.** Reaching `linux` writes to the CPU console
  and, without an answer, resets the CPU and cold-boots the default profile.
  To wait for console output without touching the device, use
  `fo uart <dut> cpu-console --expect REGEX --timeout S`.
- **`FO_SUITE` and `FO_COMPONENT` select what is restored after the job**, and
  only when declared in `container.env` before the lease starts. Their
  selections are united; a missing or unknown suite restores everything.
  Changing the variable inside a step narrows nothing. Managed `fo prepare`
  writes add their component; a job with raw UART, USB or SSH access must
  declare every component it may modify.
- **Restore does not compare versions.** Where restore is enabled, the
  baseline is rewritten from the journal even when versions match, because an
  equal version does not prove that NVM, `/home` or settings are untouched.
  After a partial restore both sides of the DUT are still verified.
- **`FO_UARTS`, `FO_USB` and `FO_TAGS` limit resources**, they do not select
  restore. External equipment is leased the same way, as a named UART.
  `FO_LEASE` (`/run/fo/lease.json`) holds the live paths and addresses and is
  rewritten after each transition: close UART and SSH clients before
  `fo state` or `fo prepare`, then read the lease again.
- **`fo flash <dut> firmware.uf2`** takes a plain UF2 without commit, target or
  manifest; checking the version is a separate step of the calling workflow.
  `fo upload` plus `fo prepare --manifest` is the interface for pinned MCU and
  Linux pairs. The workflow chooses what to install; fo-lab writes, verifies
  and compares versions.
- **Cleanup holds the job and its lease until the container is confirmed
  absent.** A failed Docker request is not proof of removal, and a cleanup
  error does not mean the device is free.
- **`/healthz` is liveness, `/readyz` is a verified free device.** A busy lab
  is not a broken service.
- **One reader per UART.** The capture broker exclusively opens each physical
  CDC device; jobs use the `logged-<channel>` path from the lease. Opening the
  physical device in parallel steals output. DTR and RTS on the proxy are local
  to the PTY and never reach the probe.
- **A place is a pair of physical USB ports, not a serial number.** Device
  nodes are named `/dev/fo/<place>/<resource>` by generated udev rules, and
  each resource has its own group.
- **Commands on the CPU console are framed** with `FO_START_<token>` and
  `FO_END_<token>`. `no FO_START… within …` means the console was slow or
  busy; by itself it is not a product failure.
- **Linux restore goes through Maskrom and a RAM-loaded recovery** that
  downloads the image from the runner host, so the recovery needs a route to
  that host. `rkdeveloptool` cannot select a device, so exactly one Rockchip
  device may be in Maskrom at a time. The installer runs under a timeout:
  `Killed` or exit 137 in a restore log is that timeout, not an out-of-memory
  kill.
- **Every push to `flipperone-github-runner` runs the hardware workflow**, on
  any branch. Commits that change only documentation use `[skip ci]`.

Queue limits, timeouts and restore policy are configuration of a particular
lab. Read them in that lab's configuration, do not assume the defaults.

## system-testing contracts

- **Default `python3 -m pytest` needs no hardware.** It runs
  `tests/framework` against fake devices. `pytest --collect-only tests/product`
  lists product tests without preparing a device, and
  `--fone-profile qualification` shows the planned Nightly selection.
  `.githooks/pre-commit` runs the unit tests once
  `git config core.hooksPath .githooks` is set.
- **A virtual environment with an editable install from another checkout runs
  that checkout's code.** When results do not match your edits, print
  `fone_testing.__file__` first.
- **`fo` is invoked from one place only**,
  `src/fone_testing/infrastructure/lab/client.py`. An architecture test fails
  on a call anywhere else.
- **Nightly selects one candidate bundle once and pins it for the whole run.**
  The Linux and the MCU parts are separate workflows on separate leases that
  test the same bundle, and the MCU part runs even when the Linux part is red.
  Release Candidate runs the same qualification on the release-candidate
  channel. The schedule and the selection policy live in
  `.github/workflows/nightly.yml` and `docs/automation/{runs,mcu}.md`.
- **Nightly and Release Candidate run the complete product catalog.** A new
  product case that no Nightly selection reaches fails collection. An earlier
  test outcome never decides whether another test runs.
- **Other repositories start workflows here.** `pr-linux-smoke.yml` is
  dispatched from outside with a published bundle URL, its size and hash and
  the expected build identity; `pr-mcu-smoke.yml` is dispatched by the MCU
  firmware build with a request describing the pull request's UF2, and the
  caller waits for a receipt. The receiving side is in this repository; read the
  calling side in the repository that builds the artifact. Hardware and
  reports stay in this repository's Actions.
- **Agents are self-contained.** Programs under `agents/linux/` run on the DUT
  with the system Python and the standard library only.
- **Every product test declares metadata and report steps.**
  `pytest.mark.fone_metadata` and an Allure title are validated at collection,
  before a device is prepared. A test body creates at least one step,
  assertions sit inside steps, and every operation on the device is its own
  step. See `docs/reference/pytest-metadata.md` and `docs/reference/dut-api.md`.
- **A product defect stays red.** Do not weaken an assertion, lengthen a
  timeout, or add a retry or skip to get a green run; fix only test errors and
  lab faults. A defect with an issue is marked through
  `tests/product/known_issues.py` as a strict expected failure linked to that
  issue, so the test keeps checking the product and an unexpected pass is the
  signal to remove the mark.
- **A run can be red with every test passed.** Publication limits the size of
  the single-file report and the number and size of evidence files
  (`src/fone_testing/reporting/evidence/`). Look at the report rendering and
  publication steps before suspecting the product.
- **Three separate outcomes:** the test result, the publication of the report,
  and the restore of the device baseline. One succeeding says nothing about
  the others.
- **Names used by external services are contracts**: the `fo` CLI, lease
  variables and paths, `fo-test:*` images, installed router resources and
  secret names. A change to scripts for external equipment does not deploy
  itself; it must be rolled out before the tests that need it are merged.

## Shared images and offline tools

fo-lab owns the job images (`images/job/`): `fo-test:runtime` and the derived
`fo-test:builder`. Product repositories contain tests, dependency locks and
build scripts; they do not build or extend job images. Updating the `fo`
client or the offline tools requires rebuilding the images. A recipe in the
repository does not prove that a rebuilt image is deployed.

The MCU A/B image converter and the audit of a saved restore status belong to
fo-lab and are packaged as a standard-library-only archive by
`python3 -m fo_lab.offline build --output NEW_PATH.pyz`. The system tests
consume that archive (`docs/automation/workloads.md`); there is no fallback to
a copied converter.

## Where the work is tracked

A defect is reported in the repository of the area it belongs to; the table
is in system-testing `docs/process/issues.md`. Testing tasks and framework
defects go to the issues of `flipperone-system-testing`; cases and results
live in TestOps. Projects per area are listed in `docs/process/workflow.md`.
A merged pull request is not a verified fix.
