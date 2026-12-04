# One joins a Wi-Fi network as a client

## User story

As a One user, I want to join available Wi-Fi networks on 2.4 and 5 GHz with
the supported authentication modes, so that I can exchange data over Wi-Fi.

## Prerequisites

- One is running Linux with NetworkManager and a working Wi-Fi interface.
- Keep an independent wired management connection to the DUT.
- A reserved MikroTik test controller is configured through `FONE_WIFI_HOST`,
  `FONE_WIFI_USER`, `FONE_WIFI_IDENTITY` and `FONE_WIFI_KNOWN_HOSTS`.
- Use only temporary APs owned by the restricted broker. See
  `docs/automation/wifi.md` and the controller in
  `src/fone_testing/infrastructure/equipment/mikrotik/`.
- The isolated test network intentionally has no Internet access. Test the
  local Wi-Fi path; Internet availability is not an acceptance criterion.

## Scenarios

Exercise the six combinations of band (2.4 GHz, 5 GHz) and authentication
(open, WPA2, WPA3). Create a unique temporary SSID for each combination.
Use fresh observations and bounded waits; do not retry failed activation
until it appears to pass. The existing Wi-Fi operations and product tests in
`tests/product/networking/wifi/test_connectivity.py` may be reused, but inspect
their actual outcomes rather than treating test selection as evidence.

## Reporting variants

| Variant ID | Variant | Expected observation |
| --- | --- | --- |
| 2ghz/open | 2.4 GHz / Open | Scan, association, DHCP, Wi-Fi gateway traffic, intact Ethernet and cleanup |
| 2ghz/wpa2 | 2.4 GHz / WPA2 | Scan, WPA2 association, DHCP, Wi-Fi gateway traffic, intact Ethernet and cleanup |
| 2ghz/wpa3 | 2.4 GHz / WPA3 | Scan, SAE association, DHCP, Wi-Fi gateway traffic, intact Ethernet and cleanup |
| 5ghz/open | 5 GHz / Open | Scan, association, DHCP, Wi-Fi gateway traffic, intact Ethernet and cleanup |
| 5ghz/wpa2 | 5 GHz / WPA2 | Scan, WPA2 association, DHCP, Wi-Fi gateway traffic, intact Ethernet and cleanup |
| 5ghz/wpa3 | 5 GHz / WPA3 | Scan, SAE association, DHCP, Wi-Fi gateway traffic, intact Ethernet and cleanup |

## Acceptance criteria

For every combination:

1. The target SSID is observed on the requested band before connection.
2. One associates with the requested SSID, BSSID, band and security mode.
3. One receives an IPv4 address from the test AP's DHCP subnet.
4. Traffic bound to the Wi-Fi interface reaches the AP gateway; Ethernet
   management traffic cannot substitute for this observation.
5. The Ethernet default route and the independent management connection remain
   usable throughout.

A missing radio or unsupported lab configuration leaves that scenario
inconclusive. A configured and supported scenario that fails on One is failed.

## Cleanup

Remove all temporary APs and DUT connection profiles, and restore the original
Wi-Fi connection, radio state and autoconnect settings in a finally block.
Use the controller's lease/watchdog and renew it before expiry if needed.
Verify that wired management still works and no test-owned connection remains.

## Evidence

Record Linux/MCU versions and the original profile. For every combination report
the observed SSID/BSSID, band, security, address, bound reachability result and
cleanup outcome. Keep passwords, private keys and the raw lease out of reports.
