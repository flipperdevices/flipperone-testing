---
phase: 01-pr47-copilot-fixes
plan: 01
subsystem: testing
tags: [flipper-one, update, recovery, copilot, btrfs]
requires: []
provides:
  - Ten verified Copilot corrections with individual commits and regressions
  - Hardware-verified update/recovery preservation and conclusive acceptance checks
affects: [user-update, release-acceptance]
tech-stack:
  added: []
  patterns: [stopped stock-reference profiles, on-device recovery journal, independent stock oracle]
key-files:
  created: [.planning/phases/01-pr47-copilot-fixes/01-REVIEW-FIX.md, .planning/phases/01-pr47-copilot-fixes/01-VERIFICATION.md]
  modified: [src/fone_testing/agents/linux/user_update.py, src/fone_testing/domains/profiles/user_update.py, tests/product/profiles/test_user_update.py, tests/framework/unit/test_user_update.py]
key-decisions:
  - Preserve all pre-existing stock builds through real stopped product profiles
  - Keep shared KDE backup contents on the DUT and restore original bytes/mode/owner
  - Reject unsupported single-key PuTTY transport before mutation
requirements-completed: [REV-01, REV-02, REV-03, REV-04, REV-05, REV-06, REV-07, REV-08, REV-09, REV-10]
coverage:
  - id: review-regressions
    description: All ten review findings have regression evidence
    verification:
      - kind: unit
        ref: tests/framework/unit/test_user_update.py
        status: pass
    human_judgment: false
  - id: hardware-update-recovery
    description: Both updated product cases preserve settings/data and restore original state
    verification:
      - kind: e2e
        ref: https://github.com/flipperdevices/flipperone-system-testing/actions/runs/44310581153
        status: pass
    human_judgment: false
completed: 2026-11-18
status: complete
---

# Phase 1 Summary

Ten Copilot findings were confirmed and corrected, with individual staged-tree
verification before each atomic commit. The original reviewed code fails nine
of ten selected regression instances; the corrected code passes all ten.

## Accomplishments
- Original stocks are protected before updater calls; actual rejection builds survive probe failures in an original-root journal.
- Remote writer budgets cannot be shortened; cleanup keeps its separate allowance through helper removal; PuTTY/password is rejected before profile mutation.
- A real saved NM connection and non-default KDE setting make persistence checks non-vacuous. Shared KDE configuration is restored.
- Artifact selection handles old pinned builds and mtime reordering; positive boots are non-pivot and kernels are checked against the independent target stock.

## Task Commits
See 01-REVIEW-FIX.md for the ten per-finding commits. No findings were skipped.

## Verification
- Focused final suite: 27 passed; A/B before: 9 failed/1 passed, after: 10 passed.
- Complete merged framework: 763 passed, 189 subtests passed; product collection: 119.
- Hardware run 44310581153 at 1a30b93: 2 passed, no failures/errors/skips, 601.87 seconds.
- Both cases report desktop_restored=true and home_fixture_removed=true, returning to original build 1305.
- fo-lab baseline restoration verified at 2026-11-18T13:24:07.726Z: Desktop 1305, kernel 7.4.0-rc1-gfd99e8d75f13, MCU 93d73772, READY/free, no jobs/leases.

## Deviations and Provenance
- GSD was initialized after a draft fix and 27 focused tests already existed, at the user's explicit request. Reviewer/fixer/verifier roles ran inline under the Codex adapter; no subagent execution is claimed.
- Main #44 merged concurrently. Resolved only the collection-count conflict, preserving its removable-media parametrization and adding the two user-update cases (119 product/246 qualification).
- Hardware ran the exact pushed head 1a30b93. The later main merge changes storage/qualification and collection metadata; update/recovery agents, lifecycle/boot/SSH code, product cases and workflow remain byte-identical. Full merged framework was rerun.

## Issues Encountered
None remain in this phase. FlipCTL UI and firmware cold-boot media selection remain separate acceptance work, not claimed here.
