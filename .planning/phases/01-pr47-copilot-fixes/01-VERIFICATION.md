---
phase: 01-pr47-copilot-fixes
verified: 2026-11-18
status: passed
score: 10/10 must-haves verified
covered_files: [".planning/phases/01-pr47-copilot-fixes/01-01-PLAN.md",".planning/phases/01-pr47-copilot-fixes/01-01-SUMMARY.md","docs/automation/linux-profile-tests.md","src/fone_testing/agents/linux/user_update.py","src/fone_testing/domains/profiles/user_update.py","tests/framework/integration/test_product_metadata.py","tests/framework/unit/test_user_update.py","tests/product/profiles/test_user_update.py"]
covered_digest: "v4:sha256:9063ba7d8b6003255129b8a2c6f0d3e7eefb009020e61c26d6d366059073e9d3"
behavior_unverified: 0
---

# Phase 1: PR47 Copilot Fixes Verification

## Goal Achievement
Correct all ten confirmed findings while preserving original DUT state and requiring
conclusive update, fresh-boot and settings/data evidence.

## Observable Truths and Requirements Coverage

| Requirement | Truth | Status | Evidence |
| --- | --- | --- | --- |
| REV-01 | Original stock builds retained | SATISFIED | Pruning regression plus real stopped keeper profiles; inspected baseline-1305 prune_stocks build-wide references; HIL original catalog restored. |
| REV-02 | Unsupported PuTTY blocked before mutation | SATISFIED | test_windows_password_transport_is_rejected_before_mutation. |
| REV-03 | Full remote writer allowance required | SATISFIED | test_shortened_host_budget_never_launches_a_remote_updater; no remote run starts with a clipped host budget. |
| REV-04 | Saved connection persistence is non-vacuous | SATISFIED | Missing-connection regression; HIL seeded real NM UUID, nonempty keyfile hashes and unchanged UUID after boot. |
| REV-05 | Pinned catalogs independent of cutoff/order | SATISFIED | 70-directory pinned-target regression and both manifest-order permutations. |
| REV-06 | Actual alternate rejection build survives failure | SATISFIED | Failed-probe regression journals 1198 before updater invocation and removes its partial stock during cleanup. |
| REV-07 | Expired tests retain cleanup allowance | SATISFIED | Expired-case regression checks the cleanup deadline during final probe removal and preserves original failure. |
| REV-08 | Non-default desktop setting restored safely | SATISFIED | Missing-setting regression, original-present/absent byte/mode/owner restoration tests, HIL SingleClick=true and desktop_restored=true. |
| REV-09 | Positive update requires a fresh kernel boot | SATISFIED | Compatible-kernel soft-reboot regression and positive HIL non-pivot boot with changed boot ID. |
| REV-10 | Kernel oracle independent of tested profile | SATISFIED | Stale retained source-kernel regression; HIL expected kernels read from verified read-only target stock. |

## Verification Runs
- Final focused regression suite: **27 passed**.
- A/B selection against reviewed head 175e6b2: **9 failed, 1 passed**; corrected source: **10 passed**.
- Each finding's staged tree was verified independently before its individual commit (14 through 27 passing cases as regressions accumulated).
- Complete framework after main #44 integration: **763 passed, 189 subtests passed**.
- Metadata integration: **10 passed**; default product collection: **119 tests**.
- Hardware run [44310581153](https://github.com/flipperdevices/flipperone-system-testing/actions/runs/44310581153), exact pushed head `1a30b9347ac797b26f18dd7a49a5bc4c7b5f939d`: **2 passed, 0 failures/errors/skips**, 601.87 seconds.
- [Allure](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/flipperone-system-tests/allure/user-update/44310581153/1/index.html) published successfully.
- HIL source/target: **1371 → 1386**, target kernel `7.4.0-rc1-g87e983e46915`.
- Both cases returned `desktop_restored=true` and `home_fixture_removed=true`, and restored original build 1305.
- Post-job baseline verified 2026-11-18T13:24:07.726Z: Desktop 1305, kernel `7.4.0-rc1-gfd99e8d75f13`, MCU `93d73772`, **READY/free**, no active jobs/leases.

## Key Link Verification
- Product cases use the UserUpdateScenario API and shipped update-profile/boot-profile tools on the leased DUT.
- Original-root journal is written before rejection updater invocation and consumed by cleanup even after probe exceptions.
- Non-default KDE backup stays on the DUT; only fingerprints and restoration outcomes become evidence.
- Target kernel/build expectations come from the verified read-only target stock, not the updated profile.
- Keeper profile origins reference real stock builds; baseline-1305 updater's live prune_stocks implementation was inspected and confirmed to retain all kinds of a referenced build.

## Main Merge and Evidence Scope
Main #44 landed concurrently and conflicted only in collection metadata. It was
merged with both changes preserved, and the complete local framework was rerun.
Update/recovery agents, lifecycle/boot/SSH code, product scenarios and the selected
workflow remain byte-identical to the HIL-tested head. The post-verification
tracking commit changes documentation only; the run SHA is recorded explicitly.

## Required Artifacts
Plan, original review, fix report with ten commit IDs, clean inline post-fix review,
regression tests and native hardware artifacts are present and substantive.
Local evidence is retained under `test-results/pr47-gsd-review/` (not committed).

## Anti-Patterns Found
No remaining actionable findings in the scoped post-fix review.

## Human Verification Required
None for this scoped phase. FlipCTL UI, firmware cold-boot media selection and
Windows/PuTTY live execution are excluded; PuTTY/password fails before mutation.
Inline role execution is recorded explicitly, without claiming independent subagent review.

## Gaps Summary
No gaps remain in REV-01 through REV-10.

## GSD Lifecycle Notices
phase.complete reported two non-blocking notices: standalone Nyquist VALIDATION.md
and SECURITY.md audits were not run. These optional audits are outside the scoped
code-review/fix workflow; this report does not claim their execution or coverage.
