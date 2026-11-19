---
phase: 02-pr47-recovery-hardening
reviewed: 2026-11-18
depth: deep
files_reviewed: 3
files_reviewed_list:
  - src/fone_testing/agents/linux/user_update.py
  - src/fone_testing/domains/profiles/user_update.py
  - tests/framework/unit/test_user_update.py
findings:
  critical: 4
  warning: 3
  info: 0
  total: 7
status: issues_found
---

# Phase 2 review

Confirmed inline against cab09a2 and fault-injection probes; GSD roles run inline.

### R2-01: REV-11 — Validate passwd home

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614947795

**Issue:** If the selected account has a different passwd home while `/home/<username>` also exists, the backup uses that directory but `sudo -H` runs the KDE tools against the account's actual home. Cleanup can then report success while leaving the real configuration modified. Use the same resolved home for backup, reads, writes and restoration, or reject mismatching homes during preflight.

### R2-02: REV-12 — Restore desktop despite deletion failures

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614947887

**Issue:** If a profile or snapshot deletion fails inside `profile.cleanup()`, shared KDE restoration is never attempted, leaving the user's configuration modified despite its available backup. Validate the exact original root and attempt shared-home restoration independently of profile deletion failures. Keep the sentinel and recovery journal until all cleanup succeeds, and preserve any cleanup errors.

### R2-03: REV-13 — Drain remote writers before recovery

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614947983

**Issue:** An SSH disconnect during `create`, `update`, or `reject` starts finalization without waiting for the remote writer to stop. The updater runs in a separate process session and can keep writing while restoration boots another root or deletes its profiles and stocks. Track remote completion independently of SSH, and stop and await the writer before restoration after a transport failure.

### R2-04: REV-14 — Retry trusted direct recovery

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614948057

**Issue:** Direct recovery makes one probe using the last selected host-key file, so a slow boot or fallback to another scenario profile can abort cleanup even when the device becomes reachable within the cleanup allowance. This leaves the test root or shared-home fixtures unrestored. Retry bounded reconnection and identify the running profile using the scenario's trusted host keys before returning to the original root, without disabling host-key verification.

### R2-05: REV-15 — Keep bootstrap sentinel

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614948129

**Issue:** After bootstrap removes this sentinel, a failure in the following `source_stock()` query leaves restoration unable to pass its sentinel check. Cleanup is then skipped, leaving protection profiles and downloaded stocks behind. Keep the verified sentinel in place when creating the pristine clone.

### R2-06: REV-16 — Verify release parent UUID

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614948195

**Issue:** Neither case checks that the newly created profile actually descends from the selected release stock. If `create-profile` creates a clone of another root with the same `BUILD_ID`, the subsequent build and boot checks can pass while the measured update did not start from the promised pristine release. Check its Btrfs parent UUID against the verified source stock before returning it.

### R2-07: REV-17 — Budget recorded cleanup work

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614948316

**Issue:** Cleanup deletes one keeper profile per pre-existing stock build, but all deletions share a fixed 180-second agent budget. For example, five successful 40-second deletions exceed that budget even though each fits its 50-second timeout, leaving keepers and later shared-home cleanup unfinished. Size the agent and host cleanup allowances from the recorded work, or reject an oversized scenario before mutation.
