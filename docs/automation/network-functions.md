# Functional network links

`tests/product/networking/links/test_functional_links.py` exercises an existing
USB NCM link and an existing Router-profile Wi-Fi AP through an independent Linux
peer. Each case acquires fresh observations and exchanges 256 KiB in each
direction, comparing different nonce-derived payloads and SHA-256 at both ends.
The TCP sockets bind to the declared interface and address on both endpoints;
management connectivity alone cannot pass a case. A failed preceding testcase is
never used as an oracle or a reason to skip these scenarios.

These cases are explicit equipment tests and are not yet part of the managed
qualification profile. They need their own hardware qualification before being
added to a release gate. Missing topology, wrong routes, absent interfaces,
association failure and malformed results fail visibly.

## Equipment and preparation

Use an existing fo-lab Linux lease with a management path separate from the tested
link. Reserve the peer exclusively for the job and pin its SSH key. The peer
requires Python 3, `ip`, noninteractive `sudo`, and Linux support for
`SO_BINDTODEVICE`. AP peers additionally require `iw`, NetworkManager and an
already acquired DHCP lease. The test does not edit network configuration,
credentials, profiles, routes, default DNS, firewall rules or services.

Prepare the topology before running a case:

- USB: connect the reserved Linux host physically to the intended DUT composite
  gadget (VID `37c1`, PID `f12f`) and configure its USB data address. The peer
  interface must use `cdc_ncm`; both endpoints must expose the configured DUT USB
  serial, and the bound configfs NCM function must own `flipusb0`.
- AP: prepare the Router profile and the desired shipped AP preset. Associate the
  reserved Wi-Fi peer with it and obtain DHCP through that link. The DUT radio
  must be in AP mode and, when a bridge is used, attached to the declared bridge.
  The peer's current BSSID must match that DUT radio, the SSID and band must match
  the topology, and DHCP's server identifier must match the declared DUT address.

The helpers create only a bounded TCP listener and temporary files under the
run's DUT workspace. The listener expires after at most 35 seconds even if the
controller is lost; the local SSH child is terminated on context exit. No daemon,
credentials or persistent network settings are installed on the peer.

## Topology and commands

Use actual interface names and addresses from the reserved equipment. These
example values are documentation, not a live stand configuration. One JSON file
can contain `usb`, `ap` or both. A case needs only its own entry.

```json
{
  "usb": {
    "interface": "flipusb0",
    "address": "10.0.0.1",
    "subnet": "10.0.0.0/24",
    "usb_serial": "REPLACE_WITH_DUT_SERIAL",
    "peer": {
      "host": "192.0.2.10",
      "user": "ci",
      "identity": "/run/qa/peer_identity",
      "known_hosts": "/run/qa/peer_known_hosts",
      "interface": "enx001122334455",
      "address": "10.0.0.2"
    }
  },
  "ap": {
    "interface": "br-lan",
    "wifi_interface": "wlan0",
    "address": "192.168.50.1",
    "subnet": "192.168.50.0/24",
    "ssid": "REPLACE_WITH_ACTUAL_AP_SSID",
    "band": "5ghz",
    "peer": {
      "host": "192.0.2.11",
      "user": "ci",
      "identity": "/run/qa/peer_identity",
      "known_hosts": "/run/qa/peer_known_hosts",
      "interface": "wlan0",
      "wifi_interface": "wlan0",
      "address": "192.168.50.10"
    }
  }
}
```

```sh
python3 -m pytest tests/product/networking/links/test_functional_links.py \
  --network-links-config /run/qa/network-links.json \
  --system-output test-results/network-links -v
```

Select one case with its node ID when only one resource is prepared. The AP case
checks one configured band per run; separate runs can qualify 2.4, 5 and 6 GHz
without pretending one active radio demonstrates all bands.

## Coverage boundaries

USB NCM traffic to the DUT is a functional gadget-link check. It does not prove a
transparent USB Network Adapter mode forwarding traffic to another uplink. That
mode needs a separate through-path topology and source contract. USB enumeration
is likewise not proof of DHCP server options, lease acquisition after reconnect,
NAT, isolation or forwarding.

The AP case proves an existing AP serves its actual associated DHCP client and
finite payload traffic. It does not toggle AP presets, freshly obtain a lease,
rotate credentials, reject incorrect credentials, test AP isolation or prove WAN
routing. These lifecycle and routing cases remain explicit coverage gaps.

Wi-Fi station coverage remains in `test_connectivity.py`: open/WPA2/WPA3 across
2.4 and 5 GHz, A→B→A switching, SSID/password rotation, and a separate hidden-SSID
scenario. Each uses temporary owned APs and restores the original DUT Wi-Fi
state through the existing cleanup watchdog.

The product contracts used here are owned by
[USB gadget setup](https://github.com/flipperdevices/flipperone-linux-build-scripts/blob/dev/overlays/usr/local/bin/usb-gadget-setup.sh),
[USB DHCP service](https://github.com/flipperdevices/flipperone-linux-build-scripts/blob/dev/overlays/configs/systemd/system/flipusb0-dhcp.service),
and the [Router profile](https://github.com/flipperdevices/flipperone-linux-build-scripts/tree/dev/overlays/profile-router).
