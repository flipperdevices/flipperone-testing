# PR #47 user-update review fixes

## What This Is
A bounded GSD project for validating and correcting Copilot review 5952655298
on flipperdevices/flipperone-system-testing PR #47, linked to issue #34.
The repository already provides two real-boot update/recovery cases; this project
hardens their preservation, cleanup and acceptance assertions.

## Core Value
A test must neither lose pre-existing DUT data nor report a pass without proving
the selected update, fresh boot and persisted settings/data.

## Requirements
### Validated
- Existing real-boot 1371 → 1386 update and checksum rejection cases ran on fone-lab.
- Existing test-features workflow supports scope=user-update and normal lab restore.
### Active
- Correct all ten independently confirmed Copilot findings (REV-01 through REV-10).
- Verify regressions, full framework, the updated PR head on hardware and post-job READY.
### Out of Scope
- FlipCTL UI automation, updater product changes, runner infrastructure changes, merge.

## Context
Branch ssecsd/user-update-recovery; reviewed head 175e6b27727f558279e7cdabe4025509c305b38d.
The user explicitly approved initializing GSD for these PR corrections on 2026-11-18.
Some draft fixes and 27 passing regression tests predate this initialization;
validation of the complete final implementation is still required.

## Constraints
- Preserve unrelated checkouts and pre-existing stocks, original root and shared home.
- Keep measured updater calls non-forced and use real published artifact manifests.
- Do not publish credentials, backup configuration contents or raw UART captures.
- Use existing fone-lab workflow and wait for verified baseline restoration.
- Execute the GSD roles inline under the Codex adapter; no subagents requested.

## Key Decisions
| Decision | Rationale | Outcome |
| --- | --- | --- |
| Single scoped phase | Ten review findings concern one transaction/test contract | Active |
| Preserve stocks through real stopped profiles | Product pruner retains referenced builds | Under verification |
| On-device KDE backup and rejection-build journal | Recovery must survive a failed probe | Under verification |

## Evolution
Update active requirements and decisions after verification; retain the evidence
and per-finding disposition in the phase review/fix artifacts.

*Last updated: 2026-11-18 after authorized GSD initialization*
