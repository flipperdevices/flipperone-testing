# Runners: how a job reaches a device, and how to look at a lab

Hardware jobs of the Flipper One repositories do not run on GitHub-hosted
machines. They run on a **lab**: a Linux host with devices attached, managed
by the **fo-lab** service from `flipperone-github-runner`. This page explains
how such a lab is built and how to look at one without disturbing it.

Nothing here names a real lab. Which labs exist, how to reach them and who
owns them is written in an [environments file](#environments) that every
person keeps on their own machine.

Contracts between a job and fo-lab (lease variables, states, restore) are in
[testing](testing.md); this page is about the lab as a system you can visit.

## What a lab is made of

| Part | What it is |
|---|---|
| Lab host | A Linux machine with the devices on its USB ports. It runs fo-lab as a root service and a Docker daemon |
| fo-lab | One service that owns everything: the pool of places, the queue, the runner slots, the job containers, DUT control, flashing, restore and UART capture |
| Place | One device under test behind its Debug Probe. A place is a pair of physical USB ports of the host, not a serial number. It has a name and tags; a job asks for tags, never for a name |
| Slot | An ephemeral GitHub runner process under an unprivileged user. It talks only to GitHub and has no access to devices or to Docker. Its name changes after every job and every service restart |
| Job container | Created by fo-lab for one job, with only the devices of the places it was given. Every workflow step is executed inside it by fo-lab |
| Lease | The right of one job to use its places, from the moment it leaves the queue until its container is confirmed gone. There is no way to take a lease by hand |
| Fake place | An emulated device. A lab made only of fake places runs anywhere Docker runs and is the way to try fo-lab itself |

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

## Three ways to look, cheapest first

Start from the top. Most questions are answered before the host is needed.

### 1. From GitHub, with no access to the lab

```sh
gh run list -R OWNER/REPO --limit 20
gh run view RUN_ID -R OWNER/REPO --log
gh run download RUN_ID -R OWNER/REPO -D DIRECTORY
```

- The job log holds the `fo-lab:` lines above, including the **lease id** and
  the reason for waiting. It also reports a probe or a device that
  re-enumerated during the lease.
- A workflow that copies `$FO_LOG_DIR` uploads the probe capture of its own
  lease as an artifact: all four channels, up to the moment of copying.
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
are choices of each lab: take them from its environment entry.

The helper script does these reads in one SSH round trip:

```sh
python3 .agents/skills/flipperone-context/scripts/lab.py envs
python3 .agents/skills/flipperone-context/scripts/lab.py status NAME          # --full adds the journal and recent sessions
python3 .agents/skills/flipperone-context/scripts/lab.py logs NAME            # newest leases that still hold evidence
python3 .agents/skills/flipperone-context/scripts/lab.py logs NAME --lease ID # one job: session.json and the tail of events.jsonl
python3 .agents/skills/flipperone-context/scripts/lab.py runs NAME            # active GitHub runs of the repositories that share the lab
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

With capture enabled the service records every UART of every place all the
time, including between jobs and during restore. Under the log directory of
the lab:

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

## What you may do, and what needs the owner of the lab

A lab is usually shared: other people's runs are on it right now.

**Free to do:** everything in the three sections above. They are reads.

**Ask first, every time:**

- Starting a hardware workflow by hand. It occupies a shared device, and a
  long one makes other jobs wait past their queue limit and get cancelled.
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

## Environments

The skill needs to know your environments but must not contain them.
`assets/environments.example.toml` shows the format with three typical kinds:
a shared lab, a fake lab in a container on your own machine, and a single
device on a desk.

1. Copy it to `~/.config/flipperone/environments.toml`, or anywhere outside
   a repository and point `FLIPPERONE_ENVIRONMENTS` at it.
2. Replace the entries with your own. Put the host address, user, key and
   jump host in `~/.ssh/config` and write only the alias here. No passwords
   or tokens in this file.
3. Never commit the filled-in copy, and do not move its contents into this
   skill.

When a task mentions a lab and there is no environments file, ask the person
which lab they mean and how they reach it. Do not look for hosts in shell
history, old logs or other people's documents.

## Other ways to have a device

- **A fake lab** is fo-lab in a privileged container with emulated places.
  It exercises the queue, the policy, the hook and the job container, with
  or without GitHub. See fo-lab `README.md`, "Running".
- **A device on a desk** is not a runner at all. The framework tests of this
  repository need no device, and the device-baseline profile can observe one
  device over SSH with `--dut-host` (`docs/automation/runs.md`). Profiles
  that install firmware or change state need a lab, because only fo-lab
  restores the device afterwards.

To build or change a lab, read fo-lab `README.md`, `docs/architecture.md`
and its deployment runbook under `docs/` and `deploy/`.
