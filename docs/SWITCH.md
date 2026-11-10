# Test VLANs on the stand switch

`switch_vlans` provides an exclusive, expiring Layer-2 equipment lease. It creates
only reserved test VLANs and access-port bindings. Cleanup removes owned resources
and restores the host uplink's original frame policy. The switch's CPU, management
IP, routes, firewall, physical uplinks and other VLAN memberships remain outside
the client API.

## Fixture API

```python
def test_topology(switch_vlans):
    wired = switch_vlans.create(2107, 'ether24')
    relay = switch_vlans.create(2108, tagged_ports=('ether2', 'ether4'))
    state = switch_vlans.status()
    switch_vlans.renew()
    switch_vlans.remove(wired)
```

The server's installed allowlists are authoritative. A VLAN needs an access port
or at least two tagged trunks. Tagged-only VLANs support an isolated path between
the Linux host and an external radio adapter. They do not create a Wi-Fi station,
Linux namespace, IP address or traffic endpoint by themselves.

The default TTL is 300 seconds; the supported range is 30–900 seconds. Only the
owner can mutate or release an active lease. Acquisition failure attempts release
of the same token because an SSH response can be lost after a committed action.
A release is successful only after the broker confirms restoration. A failure
keeps the owner/deadline so the watchdog can retry and another caller cannot
silently take over an incompletely restored switch.

## Forwarding integration

A pre-provisioned forwarding topology may include:

```json
"switch": {
  "vlan_id": 2107,
  "access_ports": ["ether24"],
  "tagged_ports": ["ether2"]
}
```

The existing forwarding fixture acquires the equipment lease, creates this VLAN
and releases it after each scenario, including a failed product assertion.
Missing switch credentials fail collection before DUT preparation. Topologies
without the optional block keep their existing explicitly configured data path.

Data endpoints must already have their correct VLAN interfaces and routes. The
current forwarding agents run Python on Linux peers; a RouterOS router requires
an explicit radio relay or traffic adapter. A disabled virtual station creation
probe does not qualify association or Ethernet↔Wi-Fi forwarding through the DUT.
Keep radio association, endpoint routing and actual DUT ingress/egress checks.

## Current stand mapping

The deployment verified on 2026-11-03 is CRS326 `10.46.20.16`, bridge `bridge1`,
RouterOS 7.24.5. Configured test VLANs are `2100–2199`.

| Port | Role | Broker handling |
| --- | --- | --- |
| `ether1` | Office uplink | Not an allowed test port |
| `ether2` | Proxmox/runner uplink, untagged VLAN 300 | Test tags allowed during the lease; PVID retained; original frame policy restored |
| `ether3` | Management/iLO | Not an allowed test port |
| `ether4` | hAP uplink, PVID 200, existing trunk | May carry a newly owned test VLAN; existing port settings retained |
| `ether23` | DUT `end0`, management in VLAN 300 | Not an allowed test port |
| `ether24` | Reserved for DUT `end1` | New owned access binding only; existing bindings are refused |

Read the actual deployed configuration before reusing this mapping elsewhere.
The configured access ports must be unused; an existing bridge/IP/DHCP binding
is refused. Additional trunks must already be on the expected bridge with
`admit-all`; installation does not convert them. The main host trunk may initially
accept untagged traffic only. The first created test VLAN opens it to tags while
keeping its PVID, ingress filtering and existing VLAN memberships. Restoration
checks the original MAC/PVID/bridge/ingress policy and foreign VLAN membership
before restoring the old frame policy. A conflicting administrator change is
reported rather than overwritten.

The broker never enables global VLAN filtering. It requires an existing
VLAN-aware bridge. The test range cannot include VLANs 200, 201, 300 or 400, and
creation also rejects collisions with VLAN table entries, ranges and interfaces.
Only physical Ethernet ports on the provisioned allowlists are accepted; the CPU
bridge interface cannot become a tagged test member.

## Administrator bootstrap

Generate a dedicated CI identity outside Git and report directories, then render:

```sh
python3 -m fone_testing.infrastructure.equipment.mikrotik_switch.provision \
  --public-key /private/path/fo-vlan-ci.pub --source 10.46.30.241/32 \
  --bridge bridge1 --trunk ether2 --additional-trunk ether4 \
  --access-port ether24 --first-vlan 2100 --last-vlan 2199 \
  --output /private/path/switch-setup.rsc
```

The renderer writes a mode-0600 file and refuses conflicting resource names.
The file contains an unused randomized account password; keep it outside Git and
artifacts. The identity uses SSH keys. Pin the switch's host key through a trusted
administrator connection before use.

Application is a separate operator action. `provision.ssh_command()` creates one
RouterOS command scope and enforces the 65535-byte limit. Both handlers are parsed
before infrastructure is installed; require the final `FO_VLAN_PROVISIONED`
marker, not only SSH exit code zero. Existing installations require an explicit
idle upgrade; the one-time installer refuses to overwrite them. Save only the
relevant non-sensitive port/VLAN settings for comparison; full router exports are
not needed by this package.

Installed resources:

| Resource | Configuration |
| --- | --- |
| User/group `fo-vlan-ci` | SSH key, explicit IPv4 `/32` source, `ssh,read` |
| `fo-vlan-control` | Bounded handler, `read,write,test`, `dont-require-permissions=yes` |
| `fo-vlan-gc` | Independent cleanup, `read,write,test`, normal permission enforcement |
| `fo-vlan-watchdog` | Netwatch localhost probe, every 15 seconds, startup delay 15 seconds |

The watchdog uses wall-clock and uptime deadlines and recognizes a reboot. It
removes only owner-tagged resources and restores the saved frame policy before
clearing the lease. The handler checks that the watchdog is enabled, valid, has
completed a probe and still invokes the expected cleanup script. An expired job
cannot renew itself or acquire a foreign lease. Cleanup also runs after partial
creation, interrupted requests and a lost response.

## Runtime credentials and CI

Set `FONE_SWITCH_HOST`, `FONE_SWITCH_USER`, `FONE_SWITCH_IDENTITY` and
`FONE_SWITCH_KNOWN_HOSTS`. For this stand, host is `10.46.20.16` and user is
`fo-vlan-ci`. The checked-in host pin is under the package's `routeros` directory.
The transport requires strict host-key checking, key-only authentication and
bounded SSH calls. Credentials are never put in the forwarding topology JSON.

[setup-switch](../.github/actions/setup-switch/action.yml) accepts the dedicated
key as `key_b64` and writes it under `$RUNNER_TEMP/fone-switch` with mode 0600.
It can be wired to a separately provisioned `FO_SWITCH_SSH_KEY_B64` secret in a
workflow that actually needs switch-backed forwarding. Bootstrap does not upload
private keys to GitHub or enable a forwarding workflow. Remove the key in an
`always()` cleanup step after that job. Preserve the existing Wi-Fi identity as
a separate account/secret.

Permanent removal is administrator-only via
[uninstall.rsc](../src/fone_testing/infrastructure/equipment/mikrotik_switch/routeros/uninstall.rsc).
It refuses active leases, leftover owned VLANs/access ports and conflicting
resource ownership. Release and verify the lease before uninstalling.

Reference: [RouterOS bridge VLAN table](https://help.mikrotik.com/docs/spaces/ROS/pages/28606465/Bridge%20VLAN%20Table).
