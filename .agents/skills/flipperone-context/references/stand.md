# The stand: getting a device to work with, and looking at a lab

A device under test (DUT) can be reached in three ways: through a hardware
job on a shared **lab**, on your own desk, or as an emulated place in a fake
lab. This page explains each, how a lab is built, and how to look at one
without disturbing it.

Nothing here names a real lab or a real device. Addresses, aliases and
credentials are read from a [`.env` file](#local-settings-and-secrets-env)
that every person keeps on their own machine.

Contracts between a job and the lab service (lease variables, states,
restore) are in [testing](testing.md).

## Getting a DUT

| You need | Use | What you get |
|---|---|---|
| To run product tests, or anything that installs firmware or changes device state | A hardware job on a lab | A leased device for the length of the job; the lab restores it afterwards |
| To watch the screen, press buttons, read consoles, flash the MCU while developing | A device on your desk with a Debug Probe | Full control; nothing restores it but you |
| To observe a running Linux without changing it | A device on your desk, over SSH | The device-baseline checks of this repository |
| To work on the lab service itself, a workflow or the job container | A fake lab | Emulated devices, anywhere Docker runs |

### A hardware job on a lab

There is no way to reserve a lab device or to open a shell on it. **The job
is the lease**: a workflow run gets a device when it starts and gives it back
when it ends. To do something on lab hardware, put it into a job.

```sh
gh workflow list -R OWNER/REPO
gh workflow run WORKFLOW.yml -R OWNER/REPO --ref BRANCH -f INPUT=VALUE
gh run watch RUN_ID -R OWNER/REPO
gh run download RUN_ID -R OWNER/REPO -D DIRECTORY
```

- `--ref BRANCH` runs the workflow file and the tests of that branch, so a
  change can be tried on hardware before it is merged.
- Which workflow fits and which inputs it takes: `docs/automation/runs.md`
  of this repository and the `workflow_dispatch` block of the workflow.
  Start with the shortest profile that answers the question.
- Inside the job the `fo` client is the way to the device: `fo info`,
  `fo state`, `fo uart`, `fo flash`, and the lease file with the live paths
  and addresses. See [testing](testing.md) and fo-lab `README.md`,
  "Inside a job".
- The result is the job log, the Allure report and the artifacts. Probe
  captures of the lease are in the artifacts when the workflow copies
  `$FO_LOG_DIR`.
- A lab is shared. Ask the person you work for before starting a run, and
  always before a long one: it makes other jobs wait past their queue limit.

### A device on your desk

- **With a Debug Probe**: the agent tools of the MCU firmware wrap the probe
  for a development machine: screenshots, button presses, both consoles,
  starting and stopping Linux, SWD and flashing. Read
  [`scripts/agent_tools/AGENT_TOOLS.md`](https://github.com/flipperdevices/flipperone-mcu-firmware/blob/dev/scripts/agent_tools/AGENT_TOOLS.md)
  in `flipperone-mcu-firmware` first; it has its own safety rules.
- **Over SSH**: the device-baseline profile observes a running Linux with
  `--dut-host`, without installing or rebooting anything
  (`docs/automation/runs.md`, `docs/automation/setup.md`).
- Profiles that install firmware or change state are for a lab, because only
  the lab restores a device afterwards. A desk device used for them stays
  the way the test left it.
- Never attach your own tools to a device that belongs to a lab.

### A fake lab

fo-lab in a privileged container with emulated places. It exercises the
queue, the policy, the runner hook and the job container, with or without
GitHub. See fo-lab `README.md`, "Running".

## Local settings and secrets: `.env`

The skill must not contain anything about a real lab or device. Everything
of that kind is read from a `.env` file. `.env.example` next to `SKILL.md`
lists the variables.

1. Copy `.env.example` to `.env` in the root of this repository (it is
   git-ignored), or to `~/.config/flipperone/.env` to share one file between
   several checkouts. `FLIPPERONE_ENV` can point at any other place.
2. Fill in what applies to you. Leave the rest empty.
3. Keep host address, user, key and jump host in `~/.ssh/config` and write
   only the alias into `.env`.

Rules for an agent:

- Do not print `.env`, read it into the conversation or copy it. To see what
  is configured, run `lab.py env`: it masks secrets.
- Load it only in the command that needs it:
  `set -a; . ./.env; set +a; COMMAND`. The framework takes the device
  password from `FONE_DUT_PASSWORD`; the other device settings are passed as
  options, for example `--dut-host "$FONE_DUT_HOST"`.
- Values from `.env` never go into a commit, a pull request, an issue, a
  report, a workflow input or a chat message. Refer to them by variable name.
- When a task needs a lab or a device and the variable is empty, ask the
  person. Do not look for hosts or passwords in shell history, old logs or
  other people's documents.
- Secrets of the CI itself (tokens, keys) are GitHub secrets of the
  repository and stay there. They are not copied into `.env`.

## What a lab is made of

A lab is a Linux host with devices attached, managed by the **fo-lab**
service from `flipperone-github-runner`.

| Part | What it is |
|---|---|
| Lab host | A Linux machine with the devices on its USB ports. It runs fo-lab as a root service and a Docker daemon |
| fo-lab | One service that owns everything: the pool of places, the queue, the runner slots, the job containers, DUT control, flashing, restore and UART capture |
| Place | One DUT behind its Debug Probe. A place is a pair of physical USB ports of the host, not a serial number. It has a name and tags; a job asks for tags, never for a name |
| Slot | An ephemeral GitHub runner process under an unprivileged user. It talks only to GitHub and has no access to devices or to Docker. Its name changes after every job and every service restart |
| Job container | Created by fo-lab for one job, with only the devices of the places it was given. Every workflow step is executed inside it by fo-lab |
| Lease | The right of one job to use its places, from the moment it leaves the queue until its container is confirmed gone |
| Fake place | An emulated device |

There are usually more slots than real devices, so a job that got a runner
may still wait for a device.

## Life of a hardware job

1. The workflow says `runs-on: [<label>]` and declares what it needs in
   `container.env`. The label is the one the lab registered its slots with;
   read it in the workflow, do not guess it.
2. A free slot takes the job. GitHub now shows it as running.
3. During "Initialize containers" fo-lab checks the request against its
   policy, puts it in a strict first-in-first-out queue and waits for places.
   The job log shows `fo-lab: lease <id>: waiting for …`, then
   `position N in the queue; <why>` while it waits, then
   `fo-lab: lease <id>: got <places>`.
4. Steps run in the job container. The lease file tells the job where its
   UARTs, USB devices and network address are.
5. When the job ends, fo-lab removes the container
   (`returning <places> for restore`), then checks the device and restores
   what the job declared it could change. Only after that is the place free
   again. Restore can take much longer than the job, and it is not part of
   the job: its outcome is not in the job result.

So "the run is queued" and "the run waits for a device" look different.
Queued in GitHub means no slot took the job: the service is down, the label
is wrong, or the repository is not allowed to use the runner group. Running
but silent in "Initialize containers" means the job waits for a device.

## Looking at a lab, cheapest way first

Most questions are answered before the host is needed.

### 1. From GitHub, with no access to the lab

```sh
gh run list -R OWNER/REPO --limit 20
gh run view RUN_ID -R OWNER/REPO --log
```

- The job log holds the `fo-lab:` lines above, including the **lease id** and
  the reason for waiting. It also reports a probe or a device that
  re-enumerated during the lease.
- Runs of every repository that shares the lab compete for the same devices.
  When a job waits, look for the run that holds the place in the other
  repositories too.

### 2. The status page of the service

When monitoring is enabled, fo-lab serves read-only HTTP on the loopback
address of the lab host. It is loopback on purpose, because console output
may contain credentials. Reach it through an SSH tunnel or by running `curl`
on the host.

| Endpoint | Answers |
|---|---|
| `/healthz` | Is the service process alive |
| `/readyz` | Is there a verified free device right now; otherwise the reason and what blocks each place |
| `/api/status` | Places, leases, slots, capture, disk, alerts as JSON |
| `/metrics` | The same for Prometheus |
| `/api/logs/<place>?file=serial.jsonl` | Tail of the current session of a place; also `events.jsonl`, `session.json`, `crash_detected.flag` |
| `/` | A dashboard that refreshes itself |

None of them touches a device: they read what the service already knows.

### 3. On the lab host

```sh
systemctl status fo-lab
journalctl -u fo-lab -n 100 --no-pager
python3 -m fo_lab status            # add --json for everything; needs root
```

`fo_lab status` talks to the service over its root-only control socket and
prints every place with its pool state, its last provisioning report step by
step, its last health check and its last USB events, then the running jobs
and the queue. Run it from the directory the service runs from, with the
configuration the service uses. The unit name, the directory and the paths
are choices of each lab; they are the `FONE_LAB_*` variables of `.env`.

The helper script does these reads in one SSH round trip:

```sh
python3 .agents/skills/flipperone-context/scripts/lab.py env               # what is configured, secrets masked
python3 .agents/skills/flipperone-context/scripts/lab.py status            # --full adds the journal and recent leases
python3 .agents/skills/flipperone-context/scripts/lab.py logs              # newest leases that still hold evidence
python3 .agents/skills/flipperone-context/scripts/lab.py logs --lease ID   # one job: session.json and the tail of events.jsonl
python3 .agents/skills/flipperone-context/scripts/lab.py runs              # active GitHub runs of the repositories that share the lab
```

It only reads. `--print` shows the commands instead of running them, which
is also how to learn what it would do on a host you may not enter.

## Reading the status

- **Pool state** of a place: `provisioning` (being checked or restored),
  `free`, `leased`, `checking` (periodic health check), `quarantine` (a check
  failed and the place is out of the pool).
- **`jobs`** lists slots with a running job, its lease and places.
  **`queue`** lists leases that wait, what they need and for how long.
- A place in `quarantine` shows the provisioning step that failed. Read that
  step and the events around it before anything else: the service already
  recorded why.
- No free device is not an outage. `/readyz` returns 503 with
  `no-free-duts` whenever every device is busy or being restored.
- A service that is alive, with a free place, and jobs still queued in
  GitHub: look at the slots (registration, runner group, allowed
  repositories), not at the devices.

## Evidence of one job

With capture enabled the service records every UART of every real place all
the time, including between jobs and during restore. Under the log directory
of the lab:

```
<place>/<UTC>_<phase>_<id>/     startup, provision, health, idle, quarantine
jobs/<lease>/<place>/           the whole lease of one job
```

Each session directory holds `session.json` (phase, times, repository and
run), `events.jsonl` (USB changes, managed operations and their results,
provisioning reports, faults), `serial.jsonl` (timestamped chunks of every
channel, both directions) and the raw bytes per channel.

- Find a job by its lease id from the job log.
- What happened to the device **after** the job is in the next provision
  session of the place; its `session.json` carries `previous_lease`.
- Chunks in `serial.jsonl` are transport reads, not lines. A marker split
  across two chunks is normal.
- Sessions are pruned by age and by total size. Evidence of an old run may
  be gone from the host and exist only in the run's artifacts. Only real
  places are captured: a lease of emulated places leaves an empty directory.
- Serial logs can contain credentials and test data. Quote the lines that
  matter; do not paste a log into an issue or a chat.

Formats, retention and crash detection are specified in fo-lab
`docs/logging.md`.

## What you may do on a lab, and what needs its owner

A lab is usually shared: other people's runs are on it right now.

**Free to do:** the reads above.

**Ask first, every time:**

- Starting a hardware workflow by hand.
- Restarting or stopping the service, changing its configuration, deploying
  a new revision, rebuilding job images. These are done only with no job and
  an empty queue; stopping waits for running hardware operations and can
  take as long as the longest of them.
- Re-checking a quarantined place (`fo_lab status --restore <place>`): it
  starts provisioning, which resets and may reflash the device.
- Anything that powers, resets or re-plugs hardware.

**Never, even with access:**

- Open a physical serial device of a place (`/dev/ttyACM*` or the original
  node). The capture broker is its only reader; a second reader steals
  output from the running job and from the evidence.
- Run OpenOCD, `picotool` or `rkdeveloptool` against a place the service
  owns. A second actor races the job or the restore in progress.
- Remove a job container or a lease file by hand. Cleanup belongs to the
  service; a container removed behind its back does not free the device.
- Copy credentials out of the host: the GitHub App key, tokens, the lab
  configuration with device passwords.

What is deployed on a host is its own fact. A lab may run a branch or a tree
exported from git rather than a clone, and job images are built separately
from the service. Before concluding that a fix in the repository is live,
check what the host says it runs.

To build or change a lab, read fo-lab `README.md`, `docs/architecture.md`
and its deployment runbook under `docs/` and `deploy/`.
