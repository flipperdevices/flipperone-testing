# Product profiles

In GitHub Actions, run `test-features` with `scope=linux-profiles`.
It expects the managed lease to start in Desktop and runs all four cases.

The first two read-only cases compare the expected product profile with the
mounted Btrfs root/catalog and require a complete kernel/initrd boot entry for
every installed profile. They distinguish stock images/snapshots from profiles
and reject missing/ambiguous booted rows.

BLS kernel/initrd paths are resolved from the Btrfs top-level filesystem in a
temporary read-only mount under `sudo unshare --mount --propagation private`.
The mount is removed on normal completion; namespace teardown contains it even
on interruption. The probe does not change profile files or boot order.

```sh
python3 -m pytest tests/product/profiles/test_catalog.py \
  --expected-product-profile Desktop --system-output test-results/profiles \
  --alluredir test-results/profiles/allure-results --allure-no-capture -v
```

This observes the profile prepared by the lease; the option does not switch it.
The profile helpers already exist (`list-profiles`, `boot-profile`, `check-profile`)
and flipctl consumes them, so functional coverage can start now. Passing catalog
checks alone does not prove that every listed root boots or implements its role.

## Real profile creation, changes, rollback and return

The two lifecycle cases use the shipped `Desktop` and `Minimal` profiles and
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
independent MCU/probe recovery and Linux baseline restore. A recovery needed to
finish the test itself is reported as a failure. The finalizer has a bounded
180-second cleanup allowance after the main test budget.

```sh
python3 -m pytest tests/product/profiles/test_catalog.py tests/product/profiles/test_boot_lifecycle.py \
  --expected-product-profile Desktop --system-timeout-seconds 1200 \
  --system-output test-results/profiles \
  --alluredir test-results/profiles/allure-results --allure-no-capture -v
```

Declare `FO_SUITE=linux` and `FO_COMPONENT=linux` in the managed job before lease
acquisition, with the CPU console, MCU/probe UARTs and DUT USB resources. Both
shipped profile roots and golden bases must be installed. A missing one fails
the scenario. These cases run on demand outside scheduled qualification.
