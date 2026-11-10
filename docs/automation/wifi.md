# Wi-Fi Test Access Points

`wifi_aps` is a function-scoped, exclusive MikroTik controller. `dut.wifi` uses
the prepared DUT's Ethernet SSH connection to configure NetworkManager. Both use
the existing test lease.

## Scenarios and acceptance

The [connectivity tests](../../tests/product/networking/wifi/test_connectivity.py)
define selected scenarios and parametrization.
Use [collection and run results](runs.md#inspect-selected-tests) to inspect
the security modes, bands, and actions selected for the revision.
Each requested connection must:

- Match the requested SSID, BSSID, band and security mode.
- Obtain an address in the test DHCP subnet.
- Ping the router with traffic bound to the Wi-Fi interface.
- Leave the Ethernet default route unchanged.

Before activation, the DUT requests a directed scan and waits up to 20 seconds
for the exact UTF-8 SSID bytes, BSSID and band in NetworkManager's AP list. This
prevents activation against a cached entry after AP reconfiguration. If the target
is still absent after 10 seconds, it requests another scan within the original
deadline: the first scan may have preceded AP readiness. Results record visibility,
wait time, scan request count and poll count. Activation failures are not retried.

The checks run in qualification or independently through `test-linux.yml` with
`suite=wifi`. For local execution, configure the router identity below and use
the command in [execution profiles](runs.md#smoke-execution).
The [completion rules](../reference/result-contract.md#qualification-completion)
define handling of unavailable preparation and failed checks.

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

This excerpt shows AP operations; product tests also declare the metadata in
[pytest metadata](../reference/pytest-metadata.md). `dut.wifi.connect(ap)` returns a `WifiConnection`;
`dut.wifi.switch(a, b, a)` returns observations for the sequence. Operations,
shared comparisons and cleanup emit steps through the [reporting facade](../reference/dut-api.md).

The controller accepts:

- SSIDs of 1–32 UTF-8 bytes.
- Open, WPA2, WPA3, mixed WPA2+WPA3 and OWE security.
- Printable PSKs of 8–63 characters where required.
- Hidden/enabled flags and the `2ghz`/`5ghz` bands.

Passwords are registered with the sanitizer, omitted from AP representations and
sent to the DUT over stdin. `status()` lists owned APs; `renew()` refreshes the
lease. The default TTL is 300 seconds, with an allowed range of 30–900 seconds.
Long scenarios must renew before expiry.

The server accepts only allowlisted AP operations and fixed RouterOS property
names. SSIDs and interface names are data. Changes to the fixture API must include
the handler's allowlist. Physical radios, channels, country, bridges, VLANs,
routing and firewall settings are outside the per-test API. Moving an AP between
bands selects the other physical radio; APs on one radio share its channel. The
handler checks available radio capacity before creating or moving an AP.

## Permanent router resources

[provision.py](../../src/fone_testing/infrastructure/equipment/mikrotik/provision.py)
defines the dedicated infrastructure. It requires enabled physical `wifi1` and
`wifi2` interfaces and refuses conflicting resource names or the test subnet.
The infrastructure ownership comment is `fo-system-testing/wifi-infrastructure`;
Netwatch's comment stores lease state.

| Resource | Configuration |
| --- | --- |
| Bridge `fo-wifi-test` | `protocol-mode=none`, no wired ports |
| IPv4 address | `172.31.250.1/24` on the test bridge |
| Pool and DHCP server `fo-wifi-test` | `.10`–`.200`, lease time `2m` |
| DHCP network `172.31.250.0/24` | Gateway `172.31.250.1`, no explicit DNS server |
| Group/user `fo-wifi-ci` | SSH key, explicit source `/32` addresses, policy `ssh,read` |
| Script `fo-wifi-control` | Policy `read,write,test`, `dont-require-permissions=yes` |
| Script `fo-wifi-gc` | Policy `read,write,test`, `dont-require-permissions=no` |
| Netwatch `fo-wifi-watchdog` | Localhost simple probe, every 15 seconds |

Place the isolation rules before established/related and fasttrack accepts.
Relative order within each chain is:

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

RouterOS's `write` permission applies beyond test APs. The CI account therefore
has `ssh,read`; the administrator-installed handler performs restricted writes.
Review the handler as privileged code. Every mutation requires a live lease token
and exact ownership checks. Its policy excludes user management, reboot and
sensitive configuration access. The account can read non-sensitive router
configuration under RouterOS's `read` permission.

## Administrator setup

Render the setup into a private directory:

```sh
wifi_setup=$(mktemp -d)
ssh-keygen -t ed25519 -N '' -f "$wifi_setup/fo-wifi-ci"
python3 -m fone_testing.infrastructure.equipment.mikrotik.provision \
  --public-key "$wifi_setup/fo-wifi-ci.pub" \
  --source 10.46.30.241/32 --output "$wifi_setup/setup.rsc"
```

Use the runner's observed NAT/egress `/32`; the command shows the configured CI
source. The renderer writes a mode-0600 file containing the public key and an
unused random account password. Keep that file, private keys and router exports
outside Git and report artifacts.

Before application, save a private `/export terse` baseline through a trusted
administrator connection. Review the generated block and the checked-in
[control.rsc](../../src/fone_testing/infrastructure/equipment/mikrotik/routeros/control.rsc)
and [watchdog.rsc](../../src/fone_testing/infrastructure/equipment/mikrotik/routeros/watchdog.rsc).
The renderer works locally; application is a separate administrator operation.

For SSH application, use `provision.ssh_command(rendered_source)` as one remote
command. RouterOS SSH interprets literal newlines as separate commands, which
loses local variable scope. The helper enforces the 65535-byte command limit.
The multiline file is suitable for inspection or administrator `/import`.
Require the final `FO_WIFI_PROVISIONED` marker: SSH exit code 0 alone does not
establish successful RouterOS execution.

Installation can leave partial dedicated resources after interruption. Inspect
those resources before retrying. The installer refuses an existing scaffold;
render a script-only upgrade with
`python3 -m fone_testing.infrastructure.equipment.mikrotik.provision --upgrade --output upgrade.rsc`.
Apply it with the same SSH helper and require `FO_WIFI_UPGRADED`. It refuses an
active lease and updates the control and cleanup scripts together.

The Netwatch probe uses `host=127.0.0.1`, `type=simple`, `interval=15s`, `timeout=1s`,
`start-delay=1s` and `startup-delay=15s`. Its test script invokes
`/system script run fo-wifi-gc use-script-permissions` after every probe. The
controller requires the enabled probe, at least one completed test and the valid
GC script before granting a lease. Keep the watchdog active before creating APs.
This setup uses Netwatch without a Scheduler entry or a Device Mode change.

After setup, verify the restricted account, network isolation, AP ownership,
connection cleanup and watchdog expiry on hardware. Compare private exports
outside the dedicated infrastructure to check for unrelated changes. Offline
tests cover controller policy and failure paths; hardware verification covers
association, DHCP, effective privileges and watchdog execution.

## CI identity

Store the dedicated private key as the single-line base64 repository secret
`FO_WIFI_SSH_KEY_B64`. Base64 transports the bytes; the secret store controls
access. The [setup-wifi action](../../.github/actions/setup-wifi/action.yml) writes a
mode-0600 key under `$RUNNER_TEMP/fone-wifi`, configures the host/user and pins the
checked-in host key. Workflow cleanup removes the private key in an always step.

For an existing leased job, set:

```sh
export FONE_WIFI_HOST=10.46.20.17 FONE_WIFI_USER=fo-wifi-ci
export FONE_WIFI_IDENTITY=/private/path/id_ed25519
export FONE_WIFI_KNOWN_HOSTS="$PWD/src/fone_testing/infrastructure/equipment/mikrotik/routeros/known_hosts"
```

The transport requires `StrictHostKeyChecking=yes`. A host-key change requires
administrator verification and an explicit
[known_hosts](../../src/fone_testing/infrastructure/equipment/mikrotik/routeros/known_hosts)
update. Keep administrator credentials separate from the CI identity. Remove
temporary developer source addresses after verification.

## Cleanup and removal

The fixture releases only its token, including after a lost acquire response.
A second caller cannot acquire or release the active owner's lease. AP mutation
requires the owner comment, virtual-interface type and expected parent radio.
Cleanup removes owned APs, dynamic bridge ports and test DHCP leases, then clears
the lock. It preserves configuration outside the test infrastructure.

Router cleanup has its own SSH timeout, independent of the qualification deadline.
The watchdog uses wall-clock and uptime deadlines and detects reboot. Handler/GC
job checks prevent concurrent allocation and cleanup. If the router is unavailable,
cleanup remains unverified until access returns. Cleanup failure is a test error.

On the DUT, temporary NetworkManager profiles use UUID ownership, root-only files
under `/run`, autoconnect off and no default-route or DNS changes. An independent
300-second cleanup timer is armed before mutation. Teardown restores the original
connection, radio and device autoconnect flag.

Permanent infrastructure removal is administrator-only.
[uninstall.rsc](../../src/fone_testing/infrastructure/equipment/mikrotik/routeros/uninstall.rsc)
refuses an active lease or ownership drift and removes the dedicated resources.
