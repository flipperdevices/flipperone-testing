# Opt-in bridge and profile checks

## Ethernet to Wi-Fi through the DUT

This tests the Router product profile's LAN bridge, not DUT Wi-Fi association with
the stand AP and not a throughput benchmark. The shipped Router configuration
uses `end1` and a Wi-Fi AP in `br-lan`; `end0` remains the management/WAN path.

```mermaid
flowchart LR
  E[Wired endpoint] <-->|Ethernet| D[DUT end1 / br-lan / Wi-Fi AP]
  D <-->|Wi-Fi| W[Independent Wi-Fi endpoint]
  C[Test controller] -. management SSH .-> E
  C -. management SSH .-> W
  C -. leased DUT SSH and MCU .-> D
```

The new cases send 4 MiB in each direction, compare sender/receiver SHA-256 and
observe the actual TCP stream entering and leaving the two DUT interfaces.
Observer coverage starts at SYN and counts unique contiguous TCP sequence ranges;
retransmissions and unrelated traffic cannot manufacture a complete stream.
The wireless peer must be associated with the DUT's actual BSSID. Both DUT
interfaces must be physical devices of the right type, enslaved to `br-lan`.
Endpoint route lookups must select their configured data interfaces. The helper
does not reconfigure default routes, NetworkManager, firewalls or physical radios.

Prerequisites:

- A prepared Router profile with its LAN bridge and AP active.
- A wired endpoint physically connected to `end1` and an independent wireless
  endpoint associated with the DUT AP, each with a separate management SSH path.
- Python 3 on each endpoint and the DUT; `ip` and `iw`; noninteractive sudo on the
  DUT for bounded AF_PACKET observation (CAP_NET_RAW and CAP_NET_ADMIN for its
  private receive buffers); known SSH keys pinned for the endpoints.
- An explicit topology derived from [the example](../examples/forwarding-topology.json).
  Replace every sample value; no endpoint identity/key is inferred from the lab.

Inside one fo-lab lease:

```sh
python3 -m pytest tests/product/networking/forwarding/test_lan_bridge.py \
  --forwarding-config /run/fo-forwarding/topology.json \
  --system-output test-results/forwarding \
  --alluredir test-results/forwarding/allure-results --allure-no-capture -v
```

An optional `switch` block provisions a reserved VLAN through `switch_vlans` and
restores the original switch configuration on teardown. Endpoint VLAN interfaces
and the Wi-Fi client still require explicit provisioning; see [Switch VLANs](../SWITCH.md).

All remote helpers have bounded lifetime and memory; they create no persistent
service or credentials. Local subprocess contexts terminate SSH children on
failure. A disconnected remote helper expires within its 30-second operation
window. This first scenario covers LAN bridging. WAN↔Wi-Fi NAT/routing, DHCP,
DNS and isolation need separate oracles/topologies; observing rewritten NAT
addresses with this bridge-only helper would correctly fail.

The observer uses per-socket buffers, not a global sysctl change, and reports its
own packet-drop statistics separately. Missing observation due to capture loss
cannot become a successful forwarding verdict or be mislabeled as a proven DUT
RX failure.

## Product profiles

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
   configuration fingerprints, profile/snapshot inventory and boot catalog.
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
6. Return to the exact original root. Verify original configuration fingerprints,
   inventory and boot-entry semantics after deleting only the test-owned profile,
   restore point and sentinel. Cleanup runs even if a product assertion fails.

Profile transitions rediscover the DUT via the leased CPU console through
state-only `fo state linux`; no old DHCP address is assumed. SSH trust files are
separate per subvolume identity. A soft-reboot can retain the kernel boot ID, so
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
shipped profile roots/golden bases must be installed; a missing one fails rather
than silently skipping the scenario. These lifecycle cases remain outside the
scheduled qualification until their complete hardware run is qualified.
