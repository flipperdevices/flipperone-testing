# Wi-Fi test access points

`wifi_aps` is a function-scoped, exclusive MikroTik controller. `dut.wifi`
uses the prepared DUT's existing Ethernet SSH lease to connect through
NetworkManager. Neither fixture selects firmware or obtains a second DUT lease.

The eight mandatory `wifi-connectivity` nightly cases cover open, WPA2 and WPA3
on both 2.4 and 5 GHz, switching A → B → A across bands, and reconnecting after
SSID/password rotation with a hidden SSID. Each connection must use the expected
BSSID and band, obtain DHCP in the test subnet, and ping the router **bound to
the Wi-Fi interface**. The Ethernet default route must remain unchanged.
Missing router credentials, skipped Wi-Fi checks, connection failures and failed
fixture cleanup fail qualification. The suite now has 101 cases in 13 phases.

Before each activation, the DUT requests a directed scan and waits up to 20
seconds for the exact UTF-8 SSID bytes, BSSID and band in NetworkManager's AP
list. Accepting a scan request does not mean the scan has finished; see the
[NetworkManager scan contract](https://networkmanager.dev/docs/libnm/latest/NMDeviceWifi.html#nm-device-wifi-request-scan-async).
This also rejects cached entries for a previous SSID on a reused BSSID. Results
record the target's visibility, wait time and poll count without dumping nearby
networks or credentials. Activation failures are still not retried.

The same checks can run independently in `tests/wifi`, using state-only Linux
readiness and a normal fo-lab lease. Dispatch `test-linux.yml` with `suite=wifi`,
or, inside an existing lease with the four `FO_WIFI_*` variables configured:

```sh
python3 -m reporting.run --suite wifi-connectivity --results test-results \
  --no-html -- tests/wifi -v --system-output test-results
```

## Fixture API

```python
def test_network_change(wifi_aps, dut):
    ap = wifi_aps.create('My test SSID', band='2ghz', security='wpa2',
                         passphrase='temporary test password')
    connection = dut.wifi.connect(ap)
    assert connection.bssid == ap.bssid
    wifi_aps.update(ap, ssid='Another SSID', band='5ghz', hidden=True,
                    passphrase='another temporary password')
    connection = dut.wifi.connect(ap)
    assert connection.ssid == 'Another SSID'
    wifi_aps.update(ap, enabled=False)
    wifi_aps.remove(ap)
```

`dut.wifi.connect(ap)` returns a `WifiConnection`; `dut.wifi.switch(a, b, a)`
returns the observations for that sequence. AP ownership identifies the existing
controller and lease. Operations, comparisons and fixture cleanup emit semantic
Allure steps through the [shared component API](COMPONENTS.md).

The controller accepts 1–32 UTF-8 SSID bytes, open/WPA2/WPA3/mixed WPA2+WPA3/OWE
security, printable 8–63 character PSKs, hidden/enabled flags and the two radio
bands. Passwords are registered with the report sanitizer, excluded from AP
representations and sent to the DUT over stdin, never written into test evidence.
`status()` reports owned APs; `renew()` refreshes the bounded lease. Long custom
scenarios must renew before the default 300-second TTL (allowed range 30–900 s).

SSID or interface names are never evaluated as RouterOS code. Arbitrary router
commands, physical radio settings, country, channel, bridges, VLANs, routing and
firewall changes are not fixture operations. Extending the API requires reviewing
the server-side allowlist too. Changing a virtual AP's band moves it to the
other existing physical radio; channels remain the physical radio's channels.

## Safety and restoration

The permanent scaffold is separate from per-test state:

| Resource | Lifetime / access |
| --- | --- |
| `fo-wifi-test` bridge, `172.31.250.1/24`, DHCP `.10`–`.200` | Permanent test-only segment, with no wired ports |
| IPv4 input / forward rules | Only DHCP and gateway ICMP allowed from test Wi-Fi; routing to/from every other interface dropped before fasttrack/established rules |
| IPv6 input / forward rules | Test segment blocked |
| `fo-wifi-ci` user/group | SSH key, explicit source `/32` addresses, `ssh,read` only; no write/reboot/policy/password/sensitive rights |
| `fo-wifi-control` | Administrator-installed data-only RPC handler; policy `read,write,test`, `dont-require-permissions=yes` |
| `fo-wifi-gc`, Netwatch `fo-wifi-watchdog` | Localhost probe runs cleanup every 15 seconds; bounded TTL and reboot detection, no Scheduler requirement |
| `fo-wifi-<owner>-<nonce>` APs | One fixture; exact owner comment plus virtual-interface and parent checks |
| DUT NetworkManager profiles | One scenario, root-only files under `/run`, UUID-owned, autoconnect off, no default route/DNS changes |
| DUT cleanup timer | Armed before mutation; independent cleanup after 300 seconds if SSH/job disappears; restores connection, radio and device autoconnect flag |

CI has no direct configuration-write privilege. RouterOS cannot scope its normal
`write` permission to selected interfaces, so the trusted handler is the write
boundary. `dont-require-permissions=yes` deliberately lets the read-only account
invoke **this handler's** restricted operations. Review changes to it as privileged
code. It does not parse/execute request text; every mutation uses fixed menu and
property names, a live lease token, and owned virtual APs. Its policy cannot
manage users, reboot, or reveal sensitive configuration. The account can read
non-sensitive router configuration, as any account with RouterOS `read` can.

The fixture releases only its own token, including after a lost acquire response.
A second caller cannot acquire or release an existing owner's lease. Teardown
uses its own SSH timeout rather than the expired nightly deadline. Cleanup
failure is visible as a test error; the router watchdog remains armed. The
watchdog uses both wall clock and uptime deadlines, and detects reboot; clock
adjustment cannot prolong a lease indefinitely. Handler/watchdog job checks
prevent them from running conflicting cleanup and allocation operations.
Router unavailability can delay cleanup until it returns; it is never reported
as verified successful restoration.

No saved full-router configuration is replayed after a test. Test cleanup removes
owned APs/dynamic bridge ports and test DHCP leases, then clears the lock; this
preserves concurrent administrator changes outside the scaffold. Existing
`wifi1`, `wifi2`, SSIDs, uplink `ether1`, management `v-mgmt`, VLAN table, services
and routes are not modified by installation or test operations.

## Router preparation and CI identity

Read-only inspection on 2026-10-24 identified `10.46.20.17` as hAP ax³
`C53UiG+5HPaxD2HPaxD`, RouterOS 7.24.5 with `wifi-qcom`. `wifi1` is 5 GHz,
`wifi2` is 2.4 GHz. Both report `max-interfaces=16`: at most 32 logical
interfaces including the two physical master configurations, leaving at most
30 additional virtual APs before other existing virtual interfaces consume slots.
24 test APs fit only if distributed within each radio's available slots.
Live qualification created and released **24 enabled test APs simultaneously**,
12 on each radio. This checks allocation/cleanup, not concurrent-client capacity.
Multiple APs on one radio share its channel; they are not independent radios.
See MikroTik's [radio/interface definitions](https://help.mikrotik.com/docs/spaces/ROS/pages/224559120/WiFi).
The broker reads actual radio capacity before creating/moving an AP.

Preparation is intentionally a separate administrator action. Render and review:

```sh
ssh-keygen -t ed25519 -N '' -f /private/tmp/fo-wifi-ci
python3 -m system_tests.wifi.provision \
  --public-key /private/tmp/fo-wifi-ci.pub \
  --source 10.46.30.241/32 --output /private/tmp/fo-wifi-setup.rsc
```

The renderer does not access the router. The generated file is mode 0600 and
contains a random, unused account password as well as the public key. Keep it
outside report artifacts. It validates script syntax before installing anything
and refuses existing names/subnets instead of overwriting them. Inspect both
[control.rsc](../system_tests/wifi/routeros/control.rsc) and
[watchdog.rsc](../system_tests/wifi/routeros/watchdog.rsc). Before application,
save a private `/export terse` baseline through the already trusted admin SSH
connection; do not put the router export into Git or CI artifacts. Apply the
reviewed block as one administrator SSH command and require the final
`FO_WIFI_PROVISIONED` marker: RouterOS may return exit code 0 for CLI errors.
The installer is not a whole-router transaction; an interrupted install may
leave only dedicated scaffold objects and a disabled CI account. Inspect these
before retrying; never solve a partial install by resetting the router.

The watchdog uses a **Netwatch simple probe to `127.0.0.1`**, interval 15 s,
timeout 1 s, start delay 1 s and startup delay 15 s. Its `test-script` calls
`/system script run fo-wifi-gc use-script-permissions` after **every** probe,
including failures. The GC script keeps only `read,write,test` and does not
disable permission checks. No external host is contacted. The controller
requires the expected probe configuration, an enabled probe, at least one
completed test and a valid GC script before granting a lease.

This works with the existing `device-mode=home,scheduler=no`: no Scheduler entry,
device-mode change, reboot or physical confirmation is needed. Netwatch is a
documented RouterOS callback mechanism; see
[Netwatch scripts and permissions](https://manual.mikrotik.com/docs/diagnostics-monitoring-and-troubleshooting/netwatch/).
Do not create test APs until the Netwatch watchdog is installed and running.

For SSH application, pass `provision.ssh_command(rendered_source)` as **one**
remote command (it enforces RouterOS's 65535-byte line limit). RouterOS SSH
processes literal newlines as separate commands; sending the rendered multiline
block directly loses its local variable scope and can continue after an error.
The multiline file is intended for inspection or an administrator's `/import`.

The source address restriction is the runner's observed NAT/egress address,
currently `10.46.30.241/32`, not a Docker bridge address. A temporary additional
developer `/32` can be included for qualification and removed afterward. Do not
distribute the administrative `eegoshin` identity to CI.

The verified existing router host public key is pinned in
[known_hosts](../system_tests/wifi/routeros/known_hosts). The transport requires
`StrictHostKeyChecking=yes`. A host-key change requires administrator verification
and an explicit update, not automatic acceptance.

Store the private CI key as the single-line base64 repository secret
`FO_WIFI_SSH_KEY_B64` in `flipperdevices/fo-system-testing`. The nightly and both
reusable callers pass it explicitly. Base64 is transport encoding, not encryption;
GitHub's secret store is the protection. The workflow writes a 0600 private key
under `$RUNNER_TEMP/fo-wifi`, outside artifacts, and removes it in an always step.
Only trusted workflows with this secret can use the broker.

For an existing leased job, configure these environment variables:

```sh
export FO_WIFI_HOST=10.46.20.17 FO_WIFI_USER=fo-wifi-ci
export FO_WIFI_IDENTITY=/private/path/id_ed25519
export FO_WIFI_KNOWN_HOSTS="$PWD/system_tests/wifi/routeros/known_hosts"
```

Normal `python3 -m pytest` remains hardware-free. Unit tests exercise successful
cleanup, failures, lost SSH responses, foreign ownership, validation, credential
encoding, host-key enforcement and native nightly failure propagation. The real
RouterOS syntax parser can validate the two scripts without installing or
executing them. Syntax and fake-controller tests do not prove real association,
DHCP, privilege boundaries or watchdog behavior; those require live qualification.

Permanent infrastructure removal is administrator-only:
[uninstall.rsc](../system_tests/wifi/routeros/uninstall.rsc) refuses an active
lease or bridge/account ownership drift and removes only the dedicated scaffold.

## Applied MikroTik changes — 2026-10-24

This is the administration record for `eegoshin@10.46.20.17`. The inventory
below was checked against the private post-qualification `/export terse`.
Record every subsequent manual router change here, including temporary probes,
script updates, access/key changes and removal: date, purpose, exact resources
and properties, verification, and the resulting cleanup/restoration state.
Keep passwords, private keys and full router exports outside the repository.

### Permanent resources installed

The infrastructure ownership comment is `fo-system-testing/wifi-infrastructure`,
except that Netwatch's comment stores the current lease JSON. The user group and
imported SSH key are identified by the dedicated account/group name.

| RouterOS resource | Applied configuration |
| --- | --- |
| Bridge `fo-wifi-test` | `protocol-mode=none`; no physical/wired ports |
| IPv4 address | `172.31.250.1/24`, network `172.31.250.0`, on `fo-wifi-test` |
| IP pool `fo-wifi-test` | `172.31.250.10-172.31.250.200` |
| DHCP server `fo-wifi-test` | Enabled on the test bridge, pool `fo-wifi-test`, `lease-time=2m` |
| DHCP network `172.31.250.0/24` | Gateway `172.31.250.1`; `dns-server=""` (no explicit DNS server configured) |
| IPv4 / IPv6 firewall | Five IPv4 and three IPv6 filter rules; exact rules below |
| Group / user `fo-wifi-ci` | Group policy `ssh,read`; user enabled; final source restriction `10.46.30.241/32`; dedicated imported public key |
| Script `fo-wifi-control` | [Checked-in source](../system_tests/wifi/routeros/control.rsc), `policy=read,write,test`, `dont-require-permissions=yes` |
| Script `fo-wifi-gc` | [Checked-in source](../system_tests/wifi/routeros/watchdog.rsc), `policy=read,write,test`, `dont-require-permissions=no` |
| Netwatch `fo-wifi-watchdog` | Enabled, `host=127.0.0.1`, `type=simple`, `interval=15s`, `timeout=1s`, `start-delay=1s`, `startup-delay=15s`; test script `/system script run fo-wifi-gc use-script-permissions`; idle comment `{"token":""}` |

The new filter rules precede the original static rules, including existing
established/related and fasttrack accepts. Relative order within each chain is:

| Family / chain | Order | Match | Action |
| --- | --- | --- | --- |
| IPv4 input | 1 | `in-interface=fo-wifi-test protocol=udp src-port=68 dst-port=67` | Accept DHCP |
| IPv4 input | 2 | `in-interface=fo-wifi-test protocol=icmp dst-address=172.31.250.1` | Accept gateway ICMP |
| IPv4 input | 3 | `in-interface=fo-wifi-test` | Drop |
| IPv4 forward | 1 | `out-interface=fo-wifi-test` | Drop |
| IPv4 forward | 2 | `in-interface=fo-wifi-test` | Drop |
| IPv6 input | 1 | `in-interface=fo-wifi-test` | Drop |
| IPv6 forward | 1 | `out-interface=fo-wifi-test` | Drop |
| IPv6 forward | 2 | `in-interface=fo-wifi-test` | Drop |

The renderer in [provision.py](../system_tests/wifi/provision.py) contains the
reproducible installation commands. This router was configured incrementally
during qualification; the final installed handler/GC sources were compared
directly with the repository files. The installer refuses an existing scaffold;
future upgrades require an explicit reviewed delta.

### Temporary actions and final disposition

- Saved a private baseline before configuration. The first SSH application
  exposed RouterOS's per-line local-variable scope; dedicated scaffold objects
  were inspected and script sources repaired using one-command execution.
  Both script syntax and live broker operations were then verified.
- A Scheduler-based cleanup attempt was rejected by Device Mode. No Scheduler
  entry was installed. Device Mode was not changed, no physical confirmation
  was attempted, and the router was not rebooted; final `attempt-count=0`.
- Created the Netwatch probe disabled for inspection, then enabled it after
  approval and updated the two dedicated scripts to use Netwatch lease state.
  Live fixes covered JSON string preservation, NUL/missing-value checks,
  explicit return values and RouterOS menu-property/local-variable shadowing.
  The final scripts and effective privileges are listed above.
- Temporarily allowed CI-user SSH from developer address `10.46.30.188/32` in
  addition to the runner. Removed that developer source before qualification
  from the runner; the final account allows only `10.46.30.241/32`.
- Imported the dedicated public key through `fo-wifi-ci.pub` on the router and
  removed that upload file. Stored the private key in repository secret
  `FO_WIFI_SSH_KEY_B64`; removed the local qualification private-key copy.
  CI removes its temporary key in an always step.
- Tried a direct configuration write as `fo-wifi-ci` using bridge name
  `fo-wifi-forbidden-probe`. Permission was denied and the bridge was not created.
- Created/updated/removed owned virtual APs to check security modes, SSID/PSK
  rotation, band changes, hidden/enabled flags, lease contention and ownership.
  Deliberately abandoned a 30-second lease to verify Netwatch cleanup, and
  created 24 enabled APs simultaneously to check capacity. All temporary APs,
  their dynamic bridge ports, test DHCP leases and lease state were cleaned.
  Timings and hardware-run evidence are in the qualification receipt below.
- Kept the permanent scaffold for CI. The checked-in uninstaller has not been
  executed on this router. Final export comparison confirmed that physical
  radios, existing SSIDs, uplink, management VLAN, routes and services retained
  their original configuration.

## Qualification receipt — 2026-10-24

Implementation was developed and qualified on `ssecsd/nightly-wifi`. Hardware
preparation and the Netwatch alternative were explicitly approved in the task
after automatic approval review. The following receipt records that focused
qualification; full nightly results are reported separately by the workflow.

- Full offline suite: **255 passed, 147 subtests passed**. Changed workflows pass
  `actionlint`; integration collection has 101 cases. Native-controller checks
  include failed association and failed AP cleanup blocking later phases.
- Read-only router inspection confirmed the hardware/radio capacity above.
  Both installed handler/GC scripts compile with `invalid=false`. Numeric-only
  JSON strings were checked on RouterOS and require
  `json.no-string-conversion` on **deserialization**, not only serialization.
- The isolated bridge, DHCP, IPv4/IPv6 isolation rules, SSH account/key and two
  scripts are installed. The account's direct configuration-write attempt was
  denied. Its source restriction is now **only `10.46.30.241/32`**; the temporary
  developer source was removed. `FO_WIFI_SSH_KEY_B64` was stored in the repository.
- The restricted key and pinned router host key were then verified from an
  ephemeral **`fo-test:runtime` container on `fone-test-runner`**, through Docker
  bridge/NAT with the final runner-only source restriction. SSH and the
  nonce-matched handler responses succeeded. The temporary private-key
  file/container were removed on exit.
- Comparing logical `/export terse` commands before/after, excluding only the
  test scaffold and export headers, confirmed the original configuration is
  unchanged. Private backup: `/private/tmp/fo-wifi-20261024/router-before.rsc`;
  no export or private key is in Git or test artifacts.
- RouterOS SSH's per-line interpretation was caught during installation. Source
  loading was corrected, both scripts verified valid, and the renderer provides
  one-line `ssh_command()` execution. Real execution also caught RouterOS's
  distinction between a missing value and literal `nil`, its requirement for a
  return value, and menu properties shadowing local `name`/`master` variables;
  the final scripts use explicit types, return values and unique AP variables.
- Netwatch is enabled and runs the limited GC script every 15 seconds while
  `device-mode=home,scheduler=no` remains unchanged. No reboot or physical
  confirmation was used. CI-key lease acquire/status/release passed. Live AP
  operations passed for open/WPA2/WPA3/mixed/OWE, numeric SSIDs/passwords,
  SSID/password/band/hidden/enabled updates, individual removal, refusal of a
  second lease and refusal of a foreign owner. Context teardown removed the APs.
- A client deliberately exited without release after creating a 30-second AP
  lease. Read-only polling observed the AP present through 36.6 seconds and gone
  at 41.8 seconds; Netwatch also cleared the owner without controller cleanup.
- Final focused hardware qualification
  [40129244127](https://github.com/flipperdevices/fo-system-testing/actions/runs/40129244127)
  passed **all 8 cases / 11 associations**, covering both bands, open/WPA2/WPA3,
  switching A → B → A and reconnecting after SSID/password rotation and hiding.
  Each association verified the BSSID, band, test DHCP address, Wi-Fi-bound
  gateway ping and unchanged Ethernet default route. All nine helper invocations
  also reported successful restoration of the original connection, radio and
  device autoconnect flag. An independent read through the same CI lease found
  no active Wi-Fi connection, test profiles, keyfiles, cleanup state or timers;
  the original enabled radio and `autoconnect=yes` were restored.
- Live qualification caught a too-short activation budget, USB Wi-Fi
  re-enumeration during teardown, and intermittent hidden-SSID activation after
  reconfiguration. The helper now allows NetworkManager's normal activation
  budget, waits for teardown to settle, explicitly scans for the requested SSID
  and reports safe failure categories/device state. It still fails unsuccessful
  associations or gateway traffic; activation failures are not retried.
- A separate live capacity check created 24 enabled APs (12 per radio), observed
  all 24 through the restricted controller, then released them. Read-only
  inspection confirmed zero test APs, an empty lease and no test bridge ports.
  Another private export comparison found no changes to the original router
  configuration. Device Mode remains `home,scheduler=no,attempt-count=0`.
- Final router inspection after hardware qualification found zero test APs,
  bridge ports and DHCP leases, an empty owner, an enabled Netwatch and the
  runner-only read-only CI account. Installed scripts match the checked-in
  sources. A further private export comparison confirmed zero changes outside
  the test scaffold.
- DUT read-only preflight found NetworkManager 1.52.1, systemd 257, one managed
  Wi-Fi interface, radio enabled and no active Wi-Fi connection. Existing SSH
  management uses Ethernet. Stand readiness was available at inspection time.

The eight DUT scenarios ran through the focused workflow in a real fo-lab lease.
Router and DUT cleanup and the lab's baseline restoration are verified. At
20:29:16 UTC `fone01` returned to **FREE**, with no jobs or queued leases.
Its final probe/UART/SSH/USB/baseline checks all passed: Linux build 1178 Desktop,
kernel `7.3.0-rc2-g28eede17bed1`, MCU `93d73772`, target 2, clean commit.

A normal `/system reboot` cannot approve device-mode changes and is not part of
this setup.

### Component/report refactor check — 2026-10-24

The `ssecsd/test-steps` refactor changes the test-side component API and Allure
steps. It made no administrative changes to MikroTik: no scripts, accounts,
firewall rules, Device Mode or Netwatch settings were modified. Hardware run
[40138663342, attempt 2](https://github.com/flipperdevices/fo-system-testing/actions/runs/40138663342/attempts/2)
stopped at MCU power validation before any Wi-Fi case acquired an AP lease.
Read-only inspection afterwards confirmed **zero test APs, bridge ports and
DHCP leases, with an empty owner token**. This run does not requalify Wi-Fi with
the new component API; see [COMPONENTS.md](COMPONENTS.md#qualification-record--2026-10-24)
for the failure, native report/history checks and outstanding hardware coverage.
