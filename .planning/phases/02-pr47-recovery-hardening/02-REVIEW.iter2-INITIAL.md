---
phase: 02-pr47-recovery-hardening
reviewed: 2026-11-19
depth: deep
findings:
  critical: 3
  warning: 6
  info: 0
  total: 9
status: issues_found
---

# Iteration 2 external review

Review 5967258551 on fe0f02d. Inline confirmation against the real source and callers.

### R3-01: REV-18 — Pin clone host keys before handover

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608766

**Issue:** `super().boot()` first connects to each new subvolume with an empty trust file and `accept-new`, so a direct password run can send DUT credentials to an impersonating SSH server after handover. If handover fails before that first connection, strict recovery also has no trusted clone key and cannot restore the original root. Authenticate and pin the clone's key through a trusted channel before requesting the boot, and retain it for both normal probes and recovery.

### R3-02: REV-19 — Recover managed lease address safely

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608817

**Issue:** Managed recovery never reacquires the lease's SSH address. In particular, if `Lab.switch_runtime('linux')` fails during a handover, it has already set `context.network` to `None`, so this probe immediately fails with `no prepared SSH lease` and cleanup cannot restore the original root even if the DUT later recovers. Reestablish the managed runtime/address before SSH recovery, while preserving the requirement to drain any active writer before an operation that might reset the DUT.

### R3-03: REV-20 — Fence pending boot timers

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608852

**Issue:** `ProfileScenario.boot()` schedules a delayed `fone-profile-*` timer, but this drain tracks only probe services. If SSH fails after the timer is queued, recovery can observe the still-running original root and delete the clone while the timer can still launch `boot-profile` against it; direct handover treats even a transient disconnect as completion. Track and fence or conclusively drain pending boot timers and their services before inspecting the runtime or starting cleanup.

### R3-04: REV-21 — Observe orphan boot entries

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608886

**Issue:** `canonical_entries` drops entries whose `subvol` is absent from the current catalog. If the rejected update leaves a boot entry for an incomplete root that it subsequently removes, the before/after comparison still passes even though the boot menu changed. Capture all boot entries here so rejection also detects orphaned entries.

### R3-05: REV-22 — Bound manifest lookup

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608917

**Issue:** When the target stock already exists, fallback selection fetches every published manifest before choosing an alternate, even after finding usable candidates. On a large or slow catalog, these serial requests can exhaust the 1,600-second agent budget before package rejection is exercised. Use an indexed or bounded lookup that preserves channel/build selection and reserves time for the download and updater.

### R3-06: REV-23 — Select independent missing rejection build

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608939

**Issue:** A valid source/target pair can make rejection impossible when the target stock is already installed: with source 1199 and target 1200, no missing build can be both newer than the source and at most the target. The test then fails before exercising package rejection, including when run after the positive case. Provide an independent missing-package fixture or a separately selected rejection build, and update the cleanup journal's allowed range to match while preserving existing stocks.

### R3-07: REV-24 — Validate complete cleanup boot catalog

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608976

**Issue:** Cleanup compares only boot entries for the original catalog, so a `delete-profile` that leaves the test clone's boot entry behind can still report success and discard the recovery receipt. After restoring the original filenames, compare the complete entry name/hash set with the preflight snapshot; fail and retain the receipt if any orphan remains.

### R3-08: REV-25 — Mark mutation only before writer enqueue

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622609007

**Issue:** `mutated` is set before any uploads or create-service launch, but restoration requires the sentinel written by the remote create action. If an upload fails or the full-budget check rejects the launch, no sentinel exists, so finalization raises `Recovery found a root outside this user-update scenario` and masks the original failure. Mark the scenario as possibly mutated immediately before the writer can be enqueued, preserving cleanup for all failures after that point.

### R3-09: REV-26 — Wait for baseline Wi-Fi reconnection

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622609042

**Issue:** This samples active Wi-Fi only once after `boot()` waits for `default.target`, which can become active before NetworkManager reconnects Wi-Fi. A DUT reached over another interface can therefore fail persistence checks even though its saved Wi-Fi connection rejoins moments later. Poll for the baseline active UUIDs with a bounded timeout before asserting equality, while still failing if they never return.
