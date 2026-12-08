# Wi-Fi test access through RouterOS REST

The [MikroTik client](../../src/fone_testing/infrastructure/equipment/mikrotik/rest.py)
uses RouterOS HTTPS REST for APs, station connections, and payload exchange.
Tests join networks on the DUT through its Ethernet management connection and
NetworkManager helper.

## Scenarios

- `TestWifiConnectivity` covers open, WPA2 and WPA3 networks on both bands,
  switching between networks, reconnecting after an SSID and password change,
  and automatically rejoining when the original SSID is restored. The `wifi`
  option in `test-linux.yml` selects these nine cases.
- `TestHiddenWifiConnectivity` joins a hidden SSID.
- `TestWifiStationTransfer` joins a test AP on MikroTik, exchanges 256 KiB each
  way, disables and re-enables the AP, and repeats the exchange after the DUT
  rejoins by itself. The DUT verifies checksums and keeps its management route.
- The [functional AP test](network-functions.md) creates a virtual MikroTik
  station with DHCP in a separate VRF, checks the DUT BSSID and DHCP server,
  and exchanges the same payload over that link.

Each AP gets its own identity and ownership comment. The fixture reads back
the configured SSID and BSSID before connecting the DUT. The DUT requests a
directed scan for exactly that network and checks its address, gateway and
management route.

The [router operations](../../src/fone_testing/infrastructure/equipment/mikrotik/wifi.py)
use REST to manage association, virtual interfaces, and temporary firewall rules.
Both payload scenarios call RouterOS Fetch over REST, with 16 chunks of 16 KiB
and a fresh nonce per exchange. Each reply must match the expected chunk.

## Administrator setup

- Use a dedicated hAP ax³ test router. Keep `wifi2` available for 2.4 GHz and
  `wifi1` for 5 GHz. Configure the `fo-wifi-test` bridge with DHCP in
  `172.31.250.0/24` and gateway `172.31.250.1`. Allow DHCP and gateway ICMP
  on the bridge and block forwarding to and from it.
- Enable RouterOS REST over HTTPS. Restrict its listener and the test user to
  the runner's source address. Grant the dedicated user
  `read,write,api,rest-api,test`. The payload scenarios also require
  `fetch=yes` in RouterOS Device Mode.
  [RouterOS REST API](https://manual.mikrotik.com/docs/developer-guides/rest-api/)
- Import [lease-watchdog.rsc](../../src/fone_testing/infrastructure/equipment/mikrotik/routeros/lease-watchdog.rsc)
  as a router administrator. It installs the shared script and a loopback
  Netwatch entry. Update the installed watchdog to the version in this checkout
  before running leased Wi-Fi tests.
- Provide `FO_WIFI_REST_URL` and `FO_WIFI_REST_USER` as GitHub variables and
  `FO_WIFI_REST_PASSWORD` as a secret. For a private CA, provide the PEM as
  single-line base64 in `FO_WIFI_REST_CA_B64`.

For a local run with a DUT lease, pass `FONE_WIFI_URL`, `FONE_WIFI_USER`,
`FONE_WIFI_PASSWORD` and optionally `FONE_WIFI_CA_B64` into the test process.

## Cleanup

Each pytest session acquires a router lease and renews it every 20 seconds.
The router gives each renewal 90 seconds. Its watchdog processes lease
requests and resource changes in the same worker. A request to change a
resource must carry its live lease ID and match the resource's ownership tag.

Fixtures ask the watchdog to remove individual resources as they finish. It
remembers cancelled resource IDs until the lease ends so a delayed create
cannot bring them back. The watchdog uses the same lease cleanup for normal
release and expiry after a process crash. It disables owned Wi-Fi interfaces,
then removes the lease's DHCP clients, firewall rules, VRFs and Wi-Fi interfaces.
The DUT has a separate timer for its NetworkManager profile. The shared bridge
and its DHCP leases have their own lifecycle.
