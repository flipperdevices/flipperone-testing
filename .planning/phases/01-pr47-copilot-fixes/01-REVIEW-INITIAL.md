---
phase: 01-pr47-copilot-fixes
reviewed: 2026-11-18
depth: standard
files_reviewed: 4
files_reviewed_list:
  - src/fone_testing/agents/linux/user_update.py
  - src/fone_testing/domains/profiles/user_update.py
  - tests/product/profiles/test_user_update.py
  - tests/framework/unit/test_user_update.py
findings:
  critical: 4
  warning: 6
  info: 0
  total: 10
status: issues_found
---

# Phase 1: Code Review Report

## Summary
All ten Copilot claims on reviewed head 175e6b2 were independently confirmed by
reading the changed source, LocalSsh, Commands.run, ProfileScenario and the shipped
update-profile pruning implementation. This report records the original findings;
fix/verification results belong in 01-REVIEW-FIX.md and 01-VERIFICATION.md.
GSD reviewer/fixer roles execute inline under the Codex skill adapter.

## Narrative Findings (AI reviewer)

### CR-01: REV-01 (external: Copilot)

**File:** `src/fone_testing/agents/linux/user_update.py:86`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610674760
**Issue:** [P1] Both updater calls can prune pre-existing stocks for builds that no surviving profile or restore point references. On a DUT with such stocks, finalization detects their deletion but cannot restore their data or original UUIDs, leaving the live catalog changed. Protect every pre-existing stock before the bootstrap and measured updates, or reject the run before mutation if preservation cannot be guaranteed.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** Keep a real stopped profile reference for every pre-existing stock build until all updater calls have ended.

### CR-02: REV-02 (external: Copilot)

**File:** `src/fone_testing/domains/profiles/user_update.py:26`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610674799
**Issue:** [P1] Direct Windows password runs use a PuTTY host-key fingerprint pinned to the original profile, ignoring the per-profile `known_hosts` files. If the clone has a different key, reconnecting and restoring the original root both fail after handover. Reject this transport before creating a clone, or implement per-profile host-key pinning.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** Reject direct PuTTY/password connections before begin/create; keep OpenSSH supported.

### CR-03: REV-03 (external: Copilot)

**File:** `src/fone_testing/domains/profiles/user_update.py:42`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610674849
**Issue:** [P1] After a slow bootstrap, `Commands.run` can shorten this SSH timeout to less than the agent's independent 1600-second budget. The host can then start restoration while the updater is still writing in its separate process session. Require the full probe and shutdown allowance before starting each long-running action, or stop and await the remote process group before cleanup.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** After uploads, require the full SSH timeout plus scheduling allowance before starting a separately budgeted writer.

### WR-01: REV-04 (external: Copilot)

**File:** `src/fone_testing/agents/linux/user_update.py:89`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610674892
**Issue:** [P2] With no saved NetworkManager connections on the original DUT, the clone inherits none and the persistence loop passes without checking a profile. This allows loss of saved connections to go untested on otherwise supported direct-SSH runs. Require a saved connection during preflight, or seed an owned connection before taking the baseline.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** Create an owned saved non-autoconnect NM connection and assert nonempty reference state and its UUID.

### WR-02: REV-05 (external: Copilot)

**File:** `src/fone_testing/agents/linux/user_update.py:162`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610674940
**Issue:** [P2] The 60-directory cutoff can hide a still-published pinned target, and `invalid_candidate()` also discards eligible builds encountered before the target in modification-time order. Either condition makes the recovery case fail before exercising the updater despite suitable artifacts being available. Resolve the target's channel independently of the recency cutoff, then select eligible candidates without depending on directory order.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** Remove the 60-directory cutoff and retain candidates until the pinned target channel is known.

### CR-04: REV-06 (external: Copilot)

**File:** `src/fone_testing/agents/linux/user_update.py:265`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610674973
**Issue:** [P1] When the pinned target stock exists, the rejection case can select another missing build, but cleanup only recognizes source/target stocks. If the updater leaves an incomplete stock or accepts the corrupt package for that alternate build, finalization skips its additions and leaves the DUT catalog changed. Persist the actual rejection build before invoking the updater and include its newly created stocks in cleanup, even when the probe fails before returning.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** Journal the actual rejection build on the original root before invoking the updater and read that journal during cleanup.

### WR-03: REV-07 (external: Copilot)

**File:** `src/fone_testing/domains/profiles/user_update.py:152`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610675008
**Issue:** [P2] If the test exhausts its overall deadline, restoring it here makes the following probe-file removal fail immediately in `context.remaining()`, even when `scenario.restore()` succeeded using the extended cleanup allowance. This leaves the uploaded directory behind and masks the original timeout. Keep the cleanup deadline in effect through the removal, restoring the original deadline in a final `finally` block.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** Restore the original deadline only after final probe-file removal.

### WR-04: REV-08 (external: Copilot)

**File:** `tests/product/profiles/test_user_update.py:27`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610675050
**Issue:** [P2] This can pass without preserving a user setting: `kreadconfig6` is called with `--default false`, and the scenario never writes `SingleClick`, so a missing setting reads as `false` both before and after the update. Seed a known non-default KDE setting, assert that value after the boot, and restore the shared home configuration during cleanup.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** Back up real kdeglobals on-device, seed SingleClick=true, assert true, and restore original bytes/mode/owner.

### WR-05: REV-09 (external: Copilot)

**File:** `tests/product/profiles/test_user_update.py:59`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610675088
**Issue:** [P2] Request a non-pivot boot here, as the recovery case does. For source and target builds with a compatible kernel and Device Tree, `boot-profile` may use its pivot/soft-reboot path, which retains the kernel boot ID; the unconditional assertion on line 67 then fails a successful update without ever exercising the intended fresh boot. Passing `cold=True` makes the requested transition match that assertion.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** Use cold=True for the positive target boot, matching the fresh boot-ID assertion.

### WR-06: REV-10 (external: Copilot)

**File:** `tests/product/profiles/test_user_update.py:62`
**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4610675130
**Issue:** [P2] The expected kernel list is taken from the updated profile under test rather than the pinned target stock or its manifest. If an update installs the target rootfs but retains and boots a source-build kernel that is also still present under that profile's `usr/lib/modules`, both kernel assertions pass. Read the expected kernel version(s) from the independently identified target stock/manifest and compare the booted kernel against those.
**Evidence:** Confirmed against the original source/callers; regression verification is required before disposition as fixed.
**Fix:** Read build, kernel set and default target from the verified read-only target stock independently of the updated profile.
