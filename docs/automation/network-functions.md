# Functional network links

`tests/product/networking/links/test_functional_links.py` exercises an existing
USB NCM link and an existing Router-profile Wi-Fi AP through an independent
peer. Each case acquires fresh observations and exchanges 256 KiB in each
direction, comparing distinct nonce-derived payloads. Linux peers also compare
SHA-256 at both ends. The DUT socket and peer connection use the declared data
paths. A failed preceding testcase is never used as an oracle or a reason to
skip these scenarios.

These equipment cases are mandatory in qualification's `functional-features`
phase and also run independently. Qualification uses the same candidate and lease
as its earlier phases; each new case rechecks live Linux and MCU identities.
Missing topology, wrong routes, absent interfaces, association failure and
malformed results fail visibly instead of skipping a case. Selection alone is
not evidence that the topology or product behavior has been validated.

## Equipment and preparation

Use an existing fo-lab Linux lease with a management path separate from the tested
link. Reserve the peer exclusively for the job and pin its SSH key. The peer
requires Python 3, `ip`, noninteractive `sudo`, and Linux support for
`SO_BINDTODEVICE`. AP peers additionally require `iw`, NetworkManager and an
already acquired DHCP lease. The test does not edit network configuration,
credentials, profiles, routes, default DNS, firewall rules or services.

Prepare the topology before running a case:

- USB: connect the reserved Linux host physically to the intended DUT USB
  gadget (VID `37c1`) and configure its USB data address. The peer
  interface must use `cdc_ncm`; both endpoints must expose the configured DUT USB
  serial, and the bound configfs NCM function must own `flipusb0`.
- AP: prepare the Router profile and the desired shipped AP preset. Associate the
  reserved Wi-Fi peer with it and obtain DHCP through that link. The DUT radio
  must be in AP mode and, when a bridge is used, attached to the declared bridge.
  The peer's current BSSID must match that DUT radio, the SSID and band must match
  the topology, and DHCP's server identifier must match the declared DUT address.

On `fone-test-runner`, the reserved SSH account runs the host-installed helper
at `/usr/local/libexec/fo-lab-network-link.py`. A change to the USB peer
observation in [`src/fone_testing/scenarios/network_link.py`](../../src/fone_testing/scenarios/network_link.py)
also needs to be applied to that helper before running against this host.

The MikroTik broker can supply the AP peer. Use an upgraded broker and
select `"peer":{"type":"mikrotik","security":"open"}` in the `ap` entry. Keep
`interface`, `wifi_interface`, `address`, `subnet`, `ssid` and `band` for
the DUT. If the AP uses a PSK, select its security mode and set `psk_env` to
`FONE_TEST_AP_PSK` or a variable beginning with `FONE_TEST_AP_PSK_`. For an
access point the profile configures itself, set `"psk_source":"dut"` instead:
the test reads the key of the connection active on `wifi_interface` from the
booted clone, so no lab credential is needed. That key is the product's shipped
default: it is kept out of logs and attachments but not masked in the report,
because the default is an ordinary word. The broker
uses its existing wired SSH connection and joins the AP from an owned virtual station in a
separate VRF. The AP must use the channel of the selected MikroTik radio. The
station verifies the DUT BSSID and DHCP server, then exchanges 256 KiB in each
direction in validated 16 KiB HTTP chunks. Release or lease expiry removes the
station, DHCP client, VRF and its firewall rules.
The payload check requires `fetch=yes` in RouterOS Device Mode. On a router
with Fetch disabled, the station association and DHCP check still work, and
`station_ping()` checks reachability through the isolated interface.

On the DUT, `network_link.py` is a scenario file started through
`dut.scenarios`: it is checked by hash on every call and delivered into the run
workspace's `scenarios/` directory whenever it is absent or stale in that root. The DUT listener is
bounded: it expires after at most 35 seconds even if the controller is lost, and
the local SSH child is terminated after 45 seconds or on context exit. Its reply
goes to a result file that the final read removes. No daemon, credentials or
persistent network settings are installed on the peer.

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
runs once per band, 5 GHz and 2.4 GHz. Each run sets regulatory country `GB`,
boots a clone of the Router profile and returns to the original profile
afterwards; the country is reset to the world domain at the end. The 5 GHz run
uses the access point the profile starts by default. The 2.4 GHz run stops it
and starts the profile's 2.4 GHz unit, because the single radio serves one band.
With a MikroTik peer the SSID, band and radio interface come from the running
access point, so `ssid` and `band` may be omitted from the `ap` entry; each
MikroTik radio must use the channel of the matching DUT preset (36 and 6).

For nightly execution, pass the same JSON through `network_links_json` to
Nightly or Linux tests. An empty input, including a scheduled run, uses repository
variable `FONE_NETWORK_LINKS_JSON`. The workflow writes the topology outside
the evidence directory with restricted permissions and removes it afterward.
Peer identities and known-host files must already exist at the configured paths
inside the job; the action does not create credentials or reserve equipment.
An absent configuration leaves the two cases to report their own setup errors.

The candidate installs the Router profile beside Desktop. The AP cases need a
separate management path and a reserved peer; they do not change the installed
Router profile itself.

## Coverage boundaries

USB NCM traffic to the DUT is a functional gadget-link check. It does not prove a
transparent USB Network Adapter mode forwarding traffic to another uplink. That
mode needs a separate through-path topology and source contract. USB enumeration
is likewise not proof of DHCP server options, lease acquisition after reconnect,
NAT, isolation or forwarding.

The AP case proves the profile's AP serves its actual associated DHCP client and
finite payload traffic on each band with a country set. It does not cover a radio
without a country or the automatic 5 GHz to 2.4 GHz fallback, and does not
rotate credentials, reject incorrect credentials, test AP isolation or prove WAN
routing. These lifecycle and routing cases remain explicit coverage gaps.

Wi-Fi station coverage remains in `test_connectivity.py`: open/WPA2/WPA3 across
2.4 and 5 GHz, A→B→A switching, SSID/password rotation, a hidden-SSID scenario
and a [station transfer across an interruption](wifi.md#station-transfer-across-an-interruption).
Each uses temporary owned APs and restores the original DUT Wi-Fi state through
the existing cleanup watchdog. The transfer case runs in `functional-features`:
it exchanges 256 KiB each way with the router hosting the AP, with the DUT end
bound to its Wi-Fi interface and SHA-256 compared with a reference, before and
after the AP is disabled and enabled again. The link must be observed down and
the DUT must rejoin the same SSID and BSSID without an activation command. It
covers one band and security mode (2.4 GHz WPA2), an outage of seconds and a
test-owned NetworkManager profile; RouterOS byte-compares the downloaded chunks
but computes no digest, so both SHA-256 values come from the DUT.

The product contracts used here are owned by
[USB gadget setup](https://github.com/flipperdevices/flipperone-linux-build-scripts/blob/dev/overlays/usr/local/bin/usb-gadget-setup.sh),
[USB DHCP service](https://github.com/flipperdevices/flipperone-linux-build-scripts/blob/dev/overlays/configs/systemd/system/flipusb0-dhcp.service),
and the [Router profile](https://github.com/flipperdevices/flipperone-linux-build-scripts/tree/dev/overlays/profile-router).
