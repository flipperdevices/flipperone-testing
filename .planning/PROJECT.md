# PR #47 user-update review fixes

## What This Is
A bounded GSD project for validating and correcting Copilot reviews 5952655298, 5957861440, 5967258551 and 5967480772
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
- Phase 2: all twenty-four follow-up findings verified (885 framework tests, 2 native HIL cases, post-job READY/free); conditional merge awaits the required approving review.
### Out of Scope
- FlipCTL UI automation, updater product changes, runner infrastructure changes.

## Context
Branch ssecsd/user-update-recovery; reviewed head 175e6b27727f558279e7cdabe4025509c305b38d.
The user explicitly approved initializing GSD for these PR corrections on 2026-11-18.
Some draft fixes and 27 passing regression tests predate this initialization;
Phase 1 is verified; Phase 2 technical requirements are verified and awaiting the external review gate.
The user authorized fixing all remaining remarks and merging only after clean
review and passing checks. Required branch approvals remain enforced.

## Constraints
- Preserve unrelated checkouts and pre-existing stocks, original root and shared home.
- Keep measured updater calls non-forced and use real published artifact manifests.
- Do not publish credentials, backup configuration contents or raw UART captures.
- Use existing fone-lab workflow and wait for verified baseline restoration.
- Execute the GSD roles inline under the Codex adapter; no subagents requested.

## Key Decisions
| Decision | Rationale | Outcome |
| --- | --- | --- |
| Bounded review phases | Original ten and twenty-four follow-up findings share one transaction/test contract | Technical verification passed; approval pending |
| Preserve stocks through real stopped profiles | Product pruner retains referenced builds | Verified |
| On-device KDE backup and rejection-build journal | Recovery must survive a failed probe | Verified |

## Evolution
Update active requirements and decisions after verification; retain the evidence
and per-finding disposition in the phase review/fix artifacts.

*Last updated: 2026-11-19 during Phase 2 verification*
