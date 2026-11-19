---
phase: 02-pr47-recovery-hardening
fixed_at: 2026-11-19
review_path: .planning/phases/02-pr47-recovery-hardening/02-REVIEW.iter2-INITIAL.md
iteration: 2
findings_in_scope: 9
fixed: 9
skipped: 0
status: all_fixed
---

# Phase 2 iteration 2 fix report

All nine findings from external review 5967258551 were confirmed inline and
fixed with individual commits. The prior seven fixes and their verification
remain in 02-REVIEW-FIX.iter1.md. No independent subagent review is claimed.
Follow-up c62ff97 drains the boot before any managed readiness request and
keeps Wi-Fi probe commands inside the polling deadline.

| Finding | Requirement | Commit | Semantic verification |
| --- | --- | --- | --- |
| R3-01 | REV-18 | 757b77e | Pin public host keys through trusted root before first SSH |
| R3-02 | REV-19 | 978aaf6 | Refresh current lease transport without state/reset |
| R3-03 | REV-20 | 0051b77 | Fence timer and service before recovery/reset |
| R3-04 | REV-21 | e5e5356 | Observe orphan BLS entries outside the catalog |
| R3-05 | REV-22 | 57ac33e | Bound parallel catalog lookup and reserve rejection time |
| R3-06 | REV-23 | 35575e4 | Independent missing build and increment-package fixture |
| R3-07 | REV-24 | ba594fd | Exact complete boot entry names/hashes required for cleanup |
| R3-08 | REV-25 | 500dda7 | Mark mutation immediately before writer enqueue |
| R3-09 | REV-26 | 2aa189b | Bounded wait for baseline active Wi-Fi UUIDs |

## Validation

154 focused profile/update/runtime checks pass (64 user-update cases).
c62ff97 framework exposed a missing report-step annotation (849 passed/1 failed);
93a727f fixes it and also pins the original public host keys for address changes.
79 final focused architecture/user-update/runtime tests pass. Final full framework
and hardware run 44429285856 at 93a727f are in progress/queued.
Hardware run 44428370686 additionally proves the setsid writer and dummy boot timer
survive loss of the whole SSH client group, then are stopped/fenced by recovery.
All nine verified external threads were resolved after their regressions passed.
No finding was skipped.
