---
phase: 02-pr47-recovery-hardening
fixed_at: 2026-11-19
review_path: .planning/phases/02-pr47-recovery-hardening/02-REVIEW-INITIAL.md
iteration: 1
findings_in_scope: 7
fixed: 7
skipped: 0
status: all_fixed
---

# Phase 2 fix report

Inline GSD reviewer/fixer roles; no independent subagent review is claimed.
Each verified external finding has a separate commit, with focused semantic
regressions. Follow-up fe0f02d also drains a cleanup writer after SSH loss,
retains the journal until protected-state checks pass, and checks the full
long-action allowance after the final request-file upload.

| Finding | Requirement | Commit | Semantic verification |
| --- | --- | --- | --- |
| R2-01 | REV-11 | b5f1839 | Mismatched passwd home rejected before fixture writes |
| R2-02 | REV-12 | 67537bc | Shared home restored despite deletion failure; both errors retained |
| R2-03 | REV-13 | 59aa5cf | Tracked cgroup drain and launch fence before restore |
| R2-04 | REV-14 | 228bd15 | Bounded strict-key recovery and original UUID guard |
| R2-05 | REV-15 | 988f1c1 | Sentinel retained across release requery and clone creation |
| R2-06 | REV-16 | 026d1cd | Same BUILD_ID with wrong Parent UUID rejected |
| R2-07 | REV-17 | 0f8b8d4 | Recorded cleanup work budgets every deletion |

## Validation

- Final focused/profile regression selection: 131 passed.
- Full framework and real hardware results are being collected separately in 02-VERIFICATION.md.
- All seven external threads resolved after their fixes and regressions. Fresh Copilot review requested on fe0f02d.
- No findings skipped.
