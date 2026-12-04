# One serves Wi-Fi clients as an access point

## User story

As a One user, I want another device to join One's Wi-Fi access point and
exchange data with it on either supported band.

## Prerequisites

- A verified Linux bundle with the Router profile installed beside the current
  profile. Desktop alone does not start the product AP.
- Independent Ethernet management, which must survive profile transitions.
- An exclusively reserved Wi-Fi client: either the configured MikroTik broker
  or a pinned Linux SSH peer. Its topology is supplied by
  `FONE_NETWORK_LINKS_CONFIG`; use its `ap` entry, never invent a peer.
- The peer can use the AP's preset channels and regulatory country is configured
  for the stand. Read `docs/automation/network-functions.md`.

## Scenarios

Exercise the Router profile's shipped 5 GHz and 2.4 GHz AP presets separately;
One's single radio does not serve both bands simultaneously.

Use a temporary Router clone through the profile lifecycle API. For each band,
wait for the actual AP and bridge to become ready, associate the reserved
external client, obtain DHCP from One and exchange 256 KiB in each direction.
Use distinct reference payloads and bind traffic to the tested interfaces.

The existing
`tests/product/networking/links/test_functional_links.py::TestFunctionalNetworkLinks::test_router_ap_payload_exchange`
provides both band variants and cleanup. Inspect its actual execution results
and attachments if reusing it. Do not replace product AP services with an
unrelated hand-written hotspot to obtain a pass.

## Reporting variants

| Variant ID | Variant | Expected observation |
| --- | --- | --- |
| 5ghz | Router AP / 5 GHz | Product AP, real client association, DHCP, bidirectional 256 KiB integrity and cleanup |
| 2ghz | Router AP / 2.4 GHz | Product AP, real client association, DHCP, bidirectional 256 KiB integrity and cleanup |

## Acceptance criteria

For each band:

1. One is running its Router AP service and LAN bridge.
2. The AP advertises its expected product SSID on the requested band.
3. The independent client's observed BSSID matches One's actual AP radio.
4. The client acquires a DHCP lease from One in the declared subnet.
5. Both directions transfer all reference bytes without mismatch over the Wi-Fi
   path. An AP process being active or One pinging itself is insufficient.
6. One returns to the original profile after the scenario; no temporary Router
   clone or peer station remains.

Missing peers, a missing Router profile or unavailable equipment make the
affected checks inconclusive. An observed product failure is failed. These
checks do not claim Internet routing, NAT, client isolation or automatic band
fallback coverage.

## Cleanup

Restore the original boot profile and regulatory state. Remove test-owned
profile clones, fallback overrides, peer stations and temporary transfer files.
Release broker resources even on failure. Verify management connectivity.

## Evidence

Record the original and tested profiles, Linux/MCU versions, AP service state,
SSID/BSSID, band, peer association and DHCP observations, byte/digest comparisons
and cleanup outcome for both variants. Omit credentials and raw lease contents.
