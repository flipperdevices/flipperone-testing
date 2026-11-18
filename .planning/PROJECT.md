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
- All ten Copilot findings corrected and verified in Phase 1: 27 focused tests, 763 full-framework tests, 2 passing hardware cases and verified post-job READY.
### Active
- None — the scoped Phase 1 is complete.
### Out of Scope
- FlipCTL UI automation, updater product changes, runner infrastructure changes, merge.

## Context
Branch ssecsd/user-update-recovery; reviewed head 175e6b27727f558279e7cdabe4025509c305b38d.
The user explicitly approved initializing GSD for these PR corrections on 2026-11-18.
Some draft fixes and 27 passing regression tests predate this initialization;
the complete final implementation and hardware restoration are now verified.

## Constraints
- Preserve unrelated checkouts and pre-existing stocks, original root and shared home.
- Keep measured updater calls non-forced and use real published artifact manifests.
- Do not publish credentials, backup configuration contents or raw UART captures.
- Use existing fone-lab workflow and wait for verified baseline restoration.
- Execute the GSD roles inline under the Codex adapter; no subagents requested.

## Key Decisions
| Decision | Rationale | Outcome |
| --- | --- | --- |
| Single scoped phase | Ten review findings concern one transaction/test contract | Complete |
| Preserve stocks through real stopped profiles | Product pruner retains referenced builds | Verified |
| On-device KDE backup and rejection-build journal | Recovery must survive a failed probe | Verified |

## Evolution
Update active requirements and decisions after verification; retain the evidence
and per-finding disposition in the phase review/fix artifacts.

*Last updated: 2026-11-18 after Phase 1 verification*
