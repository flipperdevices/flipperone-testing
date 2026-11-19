---
phase: 02-pr47-recovery-hardening
reviewed: 2026-11-19
depth: deep
findings:
  critical: 12
  warning: 12
  info: 0
  total: 24
status: issues_found
---

# Исходные замечания фазы 2

Сводка трёх проходов Copilot: 5957861440/cab09a2 (7),
5967258551/fe0f02d (9), 5967480772/c62ff97 (8). Все утверждения
проверены inline. CR/WR findings 01–24 соответствуют REV-11…REV-34;
первая фаза сохраняет отдельную историю исходных десяти замечаний.
Полная пагинация REST подтверждает 34 комментария всего.

### CR-01: REV-11 — Validate passwd home

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614947795

**Issue:** If the selected account has a different passwd home while `/home/<username>` also exists, the backup uses that directory but `sudo -H` runs the KDE tools against the account's actual home. Cleanup can then report success while leaving the real configuration modified. Use the same resolved home for backup, reads, writes and restoration, or reject mismatching homes during preflight.

### CR-02: REV-12 — Restore desktop despite deletion failures

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614947887

**Issue:** If a profile or snapshot deletion fails inside `profile.cleanup()`, shared KDE restoration is never attempted, leaving the user's configuration modified despite its available backup. Validate the exact original root and attempt shared-home restoration independently of profile deletion failures. Keep the sentinel and recovery journal until all cleanup succeeds, and preserve any cleanup errors.

### CR-03: REV-13 — Drain remote writers before recovery

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614947983

**Issue:** An SSH disconnect during `create`, `update`, or `reject` starts finalization without waiting for the remote writer to stop. The updater runs in a separate process session and can keep writing while restoration boots another root or deletes its profiles and stocks. Track remote completion independently of SSH, and stop and await the writer before restoration after a transport failure.

### CR-04: REV-14 — Retry trusted direct recovery

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614948057

**Issue:** Direct recovery makes one probe using the last selected host-key file, so a slow boot or fallback to another scenario profile can abort cleanup even when the device becomes reachable within the cleanup allowance. This leaves the test root or shared-home fixtures unrestored. Retry bounded reconnection and identify the running profile using the scenario's trusted host keys before returning to the original root, without disabling host-key verification.

### WR-05: REV-15 — Keep bootstrap sentinel

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614948129

**Issue:** After bootstrap removes this sentinel, a failure in the following `source_stock()` query leaves restoration unable to pass its sentinel check. Cleanup is then skipped, leaving protection profiles and downloaded stocks behind. Keep the verified sentinel in place when creating the pristine clone.

### WR-06: REV-16 — Verify release parent UUID

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614948195

**Issue:** Neither case checks that the newly created profile actually descends from the selected release stock. If `create-profile` creates a clone of another root with the same `BUILD_ID`, the subsequent build and boot checks can pass while the measured update did not start from the promised pristine release. Check its Btrfs parent UUID against the verified source stock before returning it.

### WR-07: REV-17 — Budget recorded cleanup work

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4614948316

**Issue:** Cleanup deletes one keeper profile per pre-existing stock build, but all deletions share a fixed 180-second agent budget. For example, five successful 40-second deletions exceed that budget even though each fits its 50-second timeout, leaving keepers and later shared-home cleanup unfinished. Size the agent and host cleanup allowances from the recorded work, or reject an oversized scenario before mutation.

### CR-08: REV-18 — Pin clone host keys before handover

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608766

**Issue:** `super().boot()` first connects to each new subvolume with an empty trust file and `accept-new`, so a direct password run can send DUT credentials to an impersonating SSH server after handover. If handover fails before that first connection, strict recovery also has no trusted clone key and cannot restore the original root. Authenticate and pin the clone's key through a trusted channel before requesting the boot, and retain it for both normal probes and recovery.

### CR-09: REV-19 — Recover managed lease address safely

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608817

**Issue:** Managed recovery never reacquires the lease's SSH address. In particular, if `Lab.switch_runtime('linux')` fails during a handover, it has already set `context.network` to `None`, so this probe immediately fails with `no prepared SSH lease` and cleanup cannot restore the original root even if the DUT later recovers. Reestablish the managed runtime/address before SSH recovery, while preserving the requirement to drain any active writer before an operation that might reset the DUT.

### CR-10: REV-20 — Fence pending boot timers

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608852

**Issue:** `ProfileScenario.boot()` schedules a delayed `fone-profile-*` timer, but this drain tracks only probe services. If SSH fails after the timer is queued, recovery can observe the still-running original root and delete the clone while the timer can still launch `boot-profile` against it; direct handover treats even a transient disconnect as completion. Track and fence or conclusively drain pending boot timers and their services before inspecting the runtime or starting cleanup.

### WR-11: REV-21 — Observe orphan boot entries

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608886

**Issue:** `canonical_entries` drops entries whose `subvol` is absent from the current catalog. If the rejected update leaves a boot entry for an incomplete root that it subsequently removes, the before/after comparison still passes even though the boot menu changed. Capture all boot entries here so rejection also detects orphaned entries.

### WR-12: REV-22 — Bound manifest lookup

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608917

**Issue:** When the target stock already exists, fallback selection fetches every published manifest before choosing an alternate, even after finding usable candidates. On a large or slow catalog, these serial requests can exhaust the 1,600-second agent budget before package rejection is exercised. Use an indexed or bounded lookup that preserves channel/build selection and reserves time for the download and updater.

### WR-13: REV-23 — Select independent missing rejection build

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608939

**Issue:** A valid source/target pair can make rejection impossible when the target stock is already installed: with source 1199 and target 1200, no missing build can be both newer than the source and at most the target. The test then fails before exercising package rejection, including when run after the positive case. Provide an independent missing-package fixture or a separately selected rejection build, and update the cleanup journal's allowed range to match while preserving existing stocks.

### WR-14: REV-24 — Validate complete cleanup boot catalog

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622608976

**Issue:** Cleanup compares only boot entries for the original catalog, so a `delete-profile` that leaves the test clone's boot entry behind can still report success and discard the recovery receipt. After restoring the original filenames, compare the complete entry name/hash set with the preflight snapshot; fail and retain the receipt if any orphan remains.

### WR-15: REV-25 — Mark mutation only before writer enqueue

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622609007

**Issue:** `mutated` is set before any uploads or create-service launch, but restoration requires the sentinel written by the remote create action. If an upload fails or the full-budget check rejects the launch, no sentinel exists, so finalization raises `Recovery found a root outside this user-update scenario` and masks the original failure. Mark the scenario as possibly mutated immediately before the writer can be enqueued, preserving cleanup for all failures after that point.

### WR-16: REV-26 — Wait for baseline Wi-Fi reconnection

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622609042

**Issue:** This samples active Wi-Fi only once after `boot()` waits for `default.target`, which can become active before NetworkManager reconnects Wi-Fi. A DUT reached over another interface can therefore fail persistence checks even though its saved Wi-Fi connection rejoins moments later. Poll for the baseline active UUIDs with a bounded timeout before asserting equality, while still failing if they never return.

### CR-17: REV-27 — Drain named units despite stale boot receipt

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622799755

**Issue:** The cached `self.last['boot_id']` can be stale if the DUT reboots before this SSH request launches the writer. After a disconnect, `user_update_control.stop()` then reports a boot-ID mismatch as successful shutdown without stopping the writer launched on the current kernel, allowing restoration to race with it. Bind launch atomically to the expected boot, or fence and drain the named unit even when the cached boot ID differs; the same issue affects `_schedule_boot()` at line 142.

### CR-18: REV-28 — Unwind SIGTERM into bounded cleanup

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622799805

**Issue:** Focused and direct runs do not install the qualification fixture's SIGTERM handler, so SIGTERM terminates pytest without running this `finally`. The independently started update service can keep running while the test profile and shared-home changes remain active. Install a termination handler for these runs that unwinds into writer draining and restoration, with a bounded cleanup grace period before exiting.

### CR-19: REV-29 — Quarantine controller after unconfirmed writer shutdown

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622799842

**Issue:** If the writer cannot be drained, this raises while `pending` remains set only on this case's scenario. Pytest then proceeds to the second user-update case using the same session-scoped controller, whose next scenario has an empty `pending` map and can launch new profile/updater writes while the first writer is still running. Quarantine the shared controller and block subsequent cases whenever shutdown cannot be confirmed; do not reset or start another writer until the outstanding one is safely drained.

### WR-20: REV-30 — Validate exact seeded configuration before baseline

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622799897

**Issue:** Both product cases use this observation as their reference configuration without checking the seeded contents. If `create-snapshot` removes the files seeded by `profile.seed()`, the configuration can be missing both before and after the update, so the equality assertion still passes. Validate the exact token-specific file contents before returning the baseline.

### WR-21: REV-31 — Restore shared home independently of planning

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622799956

**Issue:** [P2] A changed cleanup workload currently aborts before restoring the shared home. For example, if a tracked source/target stock is added between `cleanup_plan` and this check, the case leaves the user's `kdeglobals` set to `SingleClick=true` and leaves the owned home file behind, even though the exact original root was just verified. Keep the deletion-plan guard, but restore shared-home state in an independently budgeted cleanup path before reporting the plan mismatch (including when planning itself fails).

### CR-22: REV-32 — Pin original host keys independently of address

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622799999

**Issue:** Before the first clone boot, the original profile is represented here only by `old_hosts`, whose OpenSSH entry is tied to the original address; only the clone has been pinned with a wildcard. If that boot falls back to the original profile at a new DHCP address and its host key differs from the clone's, strict recovery rejects the valid original key and cannot drain the boot or restore the fixtures. Pin the original profile's public keys independently of its address before the first handover too, and include those keys in recovery.

### CR-23: REV-33 — Drain managed units without stale SSH addresses

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622800040

**Issue:** On a managed handover where the clone receives a different DHCP address, this tries to drain the boot unit using the old lease address before `switch_runtime('linux')` can rediscover the new one. `refresh_network()` only rereads the existing lease, so if it still contains the previous address recovery times out, leaving the test clone booted and preventing cleanup. Obtain the new address through a non-resetting discovery path before draining, or prove the old kernel/boot request is gone through the console before requesting lab rediscovery.

### WR-24: REV-34 — Retain pinned keys through final probe removal

**Source:** https://github.com/flipperdevices/flipperone-system-testing/pull/47#discussion_r4622800074

**Issue:** After a managed return boot, strict host-key checking is still enabled, but `restore()` and this assignment select the original address-specific `old_hosts` file. If the original root now has a different DHCP address, the final SSH removal fails despite successful cleanup, leaving the uploaded probes behind. Reselect the original profile's pinned keys for this command and restore the caller's host-key settings only in the outer `finally`.
