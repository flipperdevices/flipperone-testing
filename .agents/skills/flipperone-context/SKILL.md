---
name: flipperone-context
description: How Flipper One is built and where its code lives - the device itself (MCU and CPU, Linux, OS profiles, FlipCTL, how each part is updated), the map of repositories and their owners, and the contracts between them. Use when a task needs to understand the device, reaches beyond one repository, or it is unclear where code lives (MCU or Debug Probe firmware, the fo-lab runner service in flipperone-github-runner, how to get a device to work with, how a hardware job reaches it and how to inspect a lab, system tests, Linux kernel, U-Boot, the MCU register map, display frames, USB-PD) to choose the repository, the files to start from, and the consumers that must change together.
---

# Flipper One context

Flipper One is developed in independent repositories of the `flipperdevices`
GitHub organization. There is no common build: a change in one repository is
invisible to the others until it is published and picked up there.

This skill describes the device and is the map between repositories. Each
repository's own `AGENTS.md`, `README.md`, `CONTRIBUTING.md` and `docs/` own
the details of that repository and win over anything written here.

## Pick what to read

Read the one reference that matches the task. Read the
[repository map](references/repo-map.md) when the task crosses repositories or
the owner of the code is unclear. Do not load every reference for every request.

| Task | Reference | Start in |
|---|---|---|
| What the device is: MCU and CPU roles, power states, boot chain, OS profiles, FlipCTL, how Linux and firmware are updated | [The device](references/device.md) | The source named for the topic |
| Product tests, execution profiles, Nightly / RC / PR workflows, Allure and TestOps | [System tests and fo-lab](references/testing.md) | `flipperone-system-testing` |
| Leases, DUT states, flashing, post-job restore, UART capture, job container policy, job images | [System tests and fo-lab](references/testing.md) | `flipperone-github-runner` (the fo-lab service) |
| Getting a device to work with; how a hardware job reaches it; why a run waits; looking at a lab: status, queue, captured logs of a job; what needs the lab owner; local settings and secrets | [The stand](references/stand.md) | Your `.env`, then `flipperone-github-runner` |
| MCU firmware, targets, on-device unit tests, flash layout, updater; Debug Probe firmware | [Firmware](references/firmware.md) | `flipperone-mcu-firmware` or `flipperone-debug-probe` |
| Device tree, kernel drivers, U-Boot, display, MCU registers, UCSI, power | [Platform and contracts](references/platform.md) | The owner of the interface being changed, then its consumers |
| Acroname switch, BrainD, USB-PD test framework | [USB-PD framework](references/pd.md) | `PD-usb-tests` |
| A conclusion worth keeping for the next person | [Findings journal](references/journal.md) | — |

## Working across repositories

- **A path in a reference belongs to the repository named next to it, on
  its default branch**, not to this skill. The only files of the skill
  itself are `references/`, `.env.example`, `scripts/context.py` and
  `scripts/lab.py`. When a named file is missing
  from a local clone, the clone is probably on an older branch: read it
  with `git -C CLONE show origin/BRANCH:PATH` or on GitHub before deciding
  it does not exist.
- The other repositories are separate clones. Find out where the user keeps
  them (ask, or look at the sibling directories) instead of assuming a path.
  Do not clone, fetch or switch a branch as a side effect of reading context.
- Before changing a repository, read its local instructions and its real
  branch, HEAD and status. A cheap snapshot of the sibling directories:

  ```sh
  python3 .agents/skills/flipperone-context/scripts/context.py repos
  python3 .agents/skills/flipperone-context/scripts/context.py --root PATH repos --repo NAME --repo NAME
  ```

  It lists every direct child of the workspace root (by default the parent
  directory of this repository), tells git clones and linked worktrees from
  plain directories, and reports origin, HEAD and status. It does not fetch,
  write or open a network connection, so remote refs may be stale.
- Order of trust: the user's current instructions, then the repository's own
  instructions and code, then this skill. The references point at files; they
  do not replace reading them. Versions, pins, counts and schedules live in the
  build files and workflows, so read them there instead of quoting a number.
- When a change touches a contract from [platform](references/platform.md) or
  [testing](references/testing.md), find the owner and every consumer first and
  change them together. Say explicitly which consumer is not updated yet.
- A local checkout, the published commit, a job image, a deployed service and
  the firmware on a device are five different things. A passing local check
  proves none of the other four.

## What does not belong here

Host names, addresses, credentials, lab inventory and its current state,
personal paths, branch SHAs, run results and chat transcripts. A fact that is
true only for one machine, one bench or one day goes into that environment's
own documentation, not into this skill. The lab and the devices you can reach, and
every secret, are read from your own `.env`, which is never committed; the
variables are in `.env.example` and the rules are in
[the stand](references/stand.md#local-settings-and-secrets-env).

## Keeping it current

When you find that code moved to another owner or a contract changed, fix the
matching reference in the same pull request, with the file that proves it.
Record conclusions that were expensive to reach in the
[findings journal](references/journal.md), following the rules at its top.
