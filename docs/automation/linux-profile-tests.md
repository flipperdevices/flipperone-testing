# Product profiles

Nightly and Release Candidate include the profile catalog, Desktop-Computer/Basic boot
scenarios and both real user-update cases. They install Basic alongside Desktop-Computer,
Router and TV-Media-Box. The expected current profile comes from the pinned candidate.

Use `Profile` from `fone_testing.sdk` in scenarios. Update the
[enum values](../../src/fone_testing/platforms/linux/remote/profiles.py) when
shipped names change. The framework uses the member names for pytest case IDs
and the values for manifests, stock snapshots and device operations.

For a focused GitHub Actions rerun, run `test-features` with `scope=linux-profiles`.
It expects the managed lease to start in Desktop-Computer and selects the catalog and
profile boot/rollback scenarios.

The first two read-only cases compare the expected product profile with the
mounted Btrfs root/catalog and require a complete kernel/initrd boot entry for
every installed profile. They distinguish stock images/snapshots from profiles
and reject missing/ambiguous booted rows.

BLS kernel/initrd paths are resolved from the Btrfs top-level filesystem in a
temporary read-only mount under `sudo unshare --mount --propagation private`.
The mount is removed on normal completion; namespace teardown contains it even
on interruption. The probe does not change profile files or boot order.

```sh
python3 -m pytest tests/linux/profiles/test_catalog.py \
  --system-output test-results/profiles \
  --alluredir test-results/profiles/allure-results --allure-no-capture -v
```

Standalone runs expect `Profile.DESKTOP` by default. Override the expected name
with `--expected-product-profile` to check a different booted profile. The check
leaves the active profile unchanged.
The profile helpers already exist (`list-profiles`, `boot-profile`, `check-profile`)
and flipctl consumes them, so functional coverage can start now. Passing catalog
checks alone does not prove that every listed root boots or implements its role.

## Real profile creation, changes, rollback and return

The two lifecycle cases use the shipped `Desktop-Computer` and `Basic` profiles and
resolve their actual golden bases from `/etc/profile_origin`. They require an
installed read-only `@stock-snapshots/@<kind>_<build>_stock` containing the real
systemd product root. There are no placeholder kernel/initrd fixtures or loop
filesystems in these scenarios.

Each case performs this sequence inside one Linux lease:

1. Record the original mounted root, subvolume UUID/ID, product build, hostname,
   profile/snapshot inventory and boot catalog. Record private configuration
   fingerprints and test-file state in both the active root and the installed
   profile of the kind being cloned.
2. Create a uniquely named writable profile from the installed golden base using
   `create-profile`, then boot it with the shipped `boot-profile` command.
3. Seed controlled configuration data and capture a real read-only restore point
   with `create-snapshot`. Change the hostname, modify one file, delete another,
   and add a third.
4. Boot the original root and the new profile again. Verify that the changes
   survived the handovers, the requested subvolume is really mounted and product
   build/kernel, hostname, SSH and default systemd target are correct.
5. Return to the original root and restore the snapshot into the stopped new
   profile using `create-profile --no-keep`. Boot it and verify snapshot ancestry,
   reverted hostname/content, restored deleted data and absent post-snapshot data.
6. Return to the exact original root. After deleting the test-owned profile,
   restore point and sentinel, verify that both protected profiles retain their
   private configuration and that clone test data did not leak into either root.
   Verify the original inventory and boot entries. Cleanup runs even if a
   product assertion fails.

Profile transitions rediscover the DUT via the leased CPU console through
state-only `fo state linux`; no old DHCP address is assumed. fo-lab resets a CPU
whose console stays silent, which would cold-boot the default profile, so the
state is requested only after the handover, and the handover is watched without
touching the DUT: the test holds an SSH session to the running profile until the
handover ends it, then reads the CPU console with `fo uart` until the next
profile shows a login prompt. The next profile opens its SSH port several
seconds before that prompt, so an open port is not used as the signal.

SSH trust files are separate per subvolume identity. A soft-reboot can retain
the kernel boot ID, so
handover proof also checks a fresh SSH service invocation and the actual mounted
root UUID/ID. Reaching an SSH server alone never passes a transition.

The normal profile path never flashes firmware. Lease cleanup retains the lab's
independent MCU/probe recovery and Linux baseline restore. Verified cleanup
preserves the test verdict, even when recovery was needed. Unconfirmed
restoration blocks further DUT cases. The finalizer has a bounded 180-second
cleanup allowance after the main test budget.

```sh
python3 -m pytest tests/linux/profiles/test_catalog.py tests/e2e/profiles/test_boot_lifecycle.py \
  --system-timeout-seconds 1200 \
  --system-output test-results/profiles \
  --alluredir test-results/profiles/allure-results --allure-no-capture -v
```

Declare `FO_SUITE=linux` and `FO_COMPONENT=linux` in the managed job before lease
acquisition, with the CPU console, MCU/probe UARTs and DUT USB resources. Both
shipped profile roots and golden bases must be installed. A missing one fails
the scenario. These cases are included in Linux qualification and can also run on demand.

## User update and invalid-package recovery

`tests/e2e/user_update/test_user_update.py` contains two independent cases for
issue #34. Select the latest release's numeric rootfs build as the source and
freeze a newer published target. Both builds must ship Desktop-Computer.
The selected release stock is checked
against its actual `BUILD_ID` and read-only property; the pristine clone must
have that stock as its Btrfs parent. The original sentinel remains in place
through bootstrap and pristine clone creation.
If missing, preparation runs the shipped updater on an owned, stopped clone to
fetch the source stock, then discards that clone and creates a pristine one from
the verified release. Only a missing, explicitly selected stock requires
the host to resolve its rootfs manifest through Buildbot. Preparation passes that manifest
to the updater in a temporary single-build `FLIPPER_UPDATE_INDEX`. This also
works for pins outside the updater's 30 most recent development artifacts.
Only preparation uses `--force`. The measured upgrade uses the normal update
directory. The original running profile is not updated.
The running original profile may have package changes. Each case creates and
boots its own Desktop-Computer clone from the selected release stock.

```sh
python3 -m pytest tests/e2e/user_update/test_user_update.py \
  --user-update-source-build 1589 --user-update-target-build 1609 \
  --system-timeout-seconds 4800 --system-output test-results/user-update \
  --alluredir test-results/user-update/allure-results --allure-no-capture -v
```

The existing `FO_TEST_LINUX_UPDATE_SOURCE_BUILD` and
`FO_TEST_LINUX_UPDATE_BUILD` variables can supply the same values. The CLI
options take precedence. The example freezes the release rootfs and a published
target observed on 15 December 2026. Resolve later release and target identities
from their manifests before selecting new values.

The positive case uses the shipped `update-profile` CLI, boots the updated root
with `boot-profile --no-pivot`, and checks the target build, kernel, stock ancestry, user
configuration, home file digest and saved NetworkManager connections. The clone
inherits the original network profiles so that its real boot uses the same
hardware and connection. A real source snapshot retains the release stock while
the updater prunes unused stocks. Before any updater call, real stopped protection
profiles retain references to every pre-existing stock build, including unused
builds. The expected kernel set and default target come from the independently
identified read-only target stock, rather than the updated profile under test.

Each source clone receives an owned saved Ethernet connection with autoconnect
disabled, so the connection-persistence assertion cannot pass on an empty baseline.
The scenario also sets the real shared `kdeglobals` SingleClick key to non-default
`true` and explicitly requires that value after reboot. Original configuration
bytes, permissions and ownership are backed up on-device and restored during
cleanup before profile deletion, including when deletion subsequently fails.
The account passwd home must match the supported product home before any fixture
write. Neither backup contents nor connection secrets become report evidence.

The negative case verifies a real published Basic package (or Desktop-Computer increment
when its Basic base is already installed), then appends an empty Zstandard
skippable frame. The decompressed data stays intact. The localhost HTTP mirror
updates only the package size in its manifest and retains the published SHA-256.
A temporary `FLIPPER_UPDATE_INDEX` points only to the local
manifest. `FLIPPER_UPDATE_URL` points to the same mirror for source profiles
that still read the artifact list. The case requires a completed transfer
of the modified file from that mirror, the updater's checksum mismatch naming that file, a failing
exit, removal of the incomplete stock, identical root/catalog and boot entries,
and a fresh kernel boot into the same test root with matching configuration and
data. If the target stocks are already present, it selects another missing build
from the same channel, newer than the source. This missing rejection build is
independent of the positive target upper bound, so adjacent already-installed
target builds can still exercise a download. Its actual build is journaled for cleanup.
This prevents an installed stock from turning the rejection case into a no-op.
The selected manifest, actual corrupt digest and command output are attached.
Pinned builds remain discoverable beyond the newest 60 artifact directories;
selection does not assume modification-time order matches numeric build order.
Catalog lookup uses at most eight concurrent requests with a 180-second budget
plus bounded in-flight shutdown, reserving time for download and rejection.
Explicit HTTP 404 manifest entries left in the index are skipped; other errors
remain failures and cannot silently change the oracle.
The actual rejection build is journaled on the original root before invoking the
updater, so even a failed probe can clean partial stocks for an alternate build.

Finalization returns to the exact original root, removes owned profiles, restore
points, protection profiles, data and newly downloaded source/target/rejection
stocks, and checks protected state. Long remote actions start only with their full
SSH, agent and shutdown allowances available. The separate cleanup allowance stays
in effect through final uploaded-probe removal, including after a test timeout.
Cleanup plans enumerate owned profiles, snapshots, keepers and added stocks, with
one full product-tool timeout per deletion plus query/restoration allowance.
A changed deletion plan is rejected before profile or stock deletion; host and
agent share the plan. Shared-home restoration has its own allowance and runs
before planning, including when inventory queries or plan validation fail.
Mutating probes run as bounded systemd services with `KillMode=control-group`.
After SSH loss, recovery first fences delayed launches and synchronously drains
the service, checking its cgroup is empty before booting or deleting any profile.
The launch fence stays in `/run` until the kernel exits. If cleanup itself loses
SSH, finalization drains that writer too before ending the case. Reconnection
retries only established scenario host keys with strict host-key checking.
Before any profile boot, missing SSH host keys are generated inside the owned
clone and their public halves are read through the trusted running root. The
first connection after handover therefore uses pinned keys and strict checking;
private keys remain on the DUT. Pending boot timers and their services use the
same launch fences and are stopped before readiness calls or cleanup.
Managed recovery proves unit shutdown through the leased CPU console without
using the old SSH address. It then reads IPv4 addresses over that same non-reset
console path, waits up to 60 seconds for DHCP on the interface/MAC recorded by
preflight, and selects that interface even if its name changed. It does not
call the resetting lab-readiness operation during profile handover. Both shipped
`user@host` and default `-bash-5.2$` console prompts are supported. If a failed state
request omits the network, the still-authorized lease permits trying the previous
address only under pinned keys; runtime identity is verified separately.
Wi-Fi persistence waits up to 60 seconds for baseline active connection UUIDs.
Rejection and cleanup compare the complete BLS entry name/hash set, including
entries pointing to removed roots. Shared home is restored by a separate bounded
action before inventory planning, and again before any deletion-plan mismatch
can be reported. Original profile pins remain selected through final probe removal.
The sentinel and on-device recovery journal remain until protected-state checks
pass. Failure to confirm writer shutdown blocks further boot/deletion actions.
When the original image fails to bless its boot, finalization restores only the
original filenames of byte-identical BLS entries whose tries were spent by the
test. Failed-unit observations remain in the case evidence.

Direct SSH is also supported for these explicitly selected cases. It requires
a stable reachable address across boots and OpenSSH credentials for each cloned
profile. For password authentication set `FONE_DUT_PASSWORD` privately and install
`sshpass` on the test host. Add `--dut-host <IP>` and, if needed, `--dut-user`,
`--dut-port` or `--dut-identity` to the invocation. Run the test host on `avha` to
use its direct Wi-Fi address to Flipper One. Managed runs continue to rediscover
addresses through the leased CPU console. Windows password/PuTTY connections are
rejected before profile mutation because their single pinned host key cannot
follow per-profile host-key changes; Windows OpenSSH key authentication remains
supported.

These cases cover the shipped CLI and explicit selection of the updated profile.
The FlipCTL button path and firmware's cold-boot media selection are recorded
separately in the manual acceptance evidence.

For a managed hardware run, dispatch the existing `test-features` workflow with
`scope=user-update`, `linux_update_source_build=1589` and
`linux_update_build=1609`, selecting the branch or commit under test. This scope
runs exactly the two cases, skips unrelated AP/topology setup, and retains the
native results, diagnostics and Allure report. The job uses the normal `fone-lab`
lease and Linux baseline restoration.
