# One reconnects after its Wi-Fi network returns

## User story

As a One user, I want Wi-Fi to reconnect automatically after the access point
briefly disappears, so that I can resume transferring data without reconnecting
manually.

## Prerequisites

Use the reserved MikroTik controller configured by the `FONE_WIFI_*` variables,
a working Linux Wi-Fi interface and independent Ethernet management. The broker
must support AP payload exchange and RouterOS Fetch. Read
`docs/automation/wifi.md#station-transfer-across-an-interruption` before acting.

## Scenarios

On one temporary WPA2 2.4 GHz AP:

1. Connect One and exchange 256 KiB of reference data in each direction over
   the Wi-Fi interface.
2. Disable only this test-owned AP and observe the DUT's carrier go down
   within 30 seconds.
3. Enable the same AP with the same BSSID.
4. Observe One rejoin automatically within 90 seconds. Do not send an explicit
   reconnect or connection activation command. Directed scans are permitted
   as described by the existing scenario.
5. Exchange a fresh 256 KiB payload in each direction after recovery.

The existing operation `dut.wifi.transfer_across_interruption(ap)` and
`TestWifiStationTransfer` implement a bounded version of this scenario and
may be reused. Examine their results and evidence.

## Reporting variants

| Variant ID | Variant | Expected observation |
| --- | --- | --- |
| 2ghz/wpa2 | Reconnect / 2.4 GHz WPA2 | Bidirectional 256 KiB, carrier loss within 30 s, automatic rejoin within 90 s, fresh transfer and cleanup |

## Acceptance criteria

- Association, SSID, BSSID, band, DHCP and Wi-Fi-bound gateway reachability
  are confirmed before and after the interruption.
- The loss of carrier is observed while the AP is disabled.
- Rejoining needs no manual activation.
- Byte counts and reference digests agree for both directions of both exchanges.
- Ethernet management and its default route remain intact.
- Missing broker capabilities or unobserved stages are inconclusive; an
  observed failure of the prepared product scenario is failed.

## Cleanup

Even after failure, release the AP and its broker lease, remove the temporary
DUT profile and transfer helper, and restore the original Wi-Fi state.
Verify cleanup and management connectivity.

## Evidence

Report identities, interruption and recovery timings, whether any activation
was sent, association observations, byte counts, digest comparisons and cleanup.
Do not include credentials or raw lease contents.
