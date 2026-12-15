# Functional coverage boundaries

A test proves only its observed behavior on the selected candidate and topology.
Readiness, a driver binding, a responsive API and an application completing its
main task are different assertions. Product goals in `docs/product` are a scope
catalogue, not evidence that those goals have automated coverage.

## Execution and ownership

```mermaid
flowchart LR
    C[Candidate selection] --> Q[Ordered qualification]
    L[fo-lab lease and baseline restore] --> Q
    L --> F[Independent feature scenarios]
    Q --> I[Inventory and identity]
    Q --> W[Integrity and sustained workloads]
    Q --> R[Boot and MCU transitions]
    Q --> F
    F --> N[Network traffic and client identity]
    F --> A[FlipCTL and application lifecycle]
    F --> P[Profiles and Linux update transaction]
    I --> E[Native results and evidence]
    W --> E
    R --> E
    N --> E
    A --> E
    P --> E
```

fo-lab owns lease isolation, preparation and final baseline restoration.
Product tests own the action and expected outcome. A test must acquire and
verify its own needed resource state, restore its changes even on assertion
failure, and report its own result. A previous testcase verdict must not decide
whether this testcase executes. An absent peer or service fails the selected
case's setup or action; it does not create a success or a cascade of skips.

Nightly qualifies one candidate with separate Linux and MCU leases. Together they
select their declared qualification checks, including preparation and repeated checkpoints.
The collected profile plan and each run's native inventory are the source of
truth for the selected cases. Runtime baselines,
profile catalog checks, Desktop-Computer/Basic boot and rollback, physical MediaBox HDMI
playback and both real user-update cases are mandatory. SD file verification is
selected too; an absent card is reported as an explicit resource skip.
Every feature and user-update case checks live Linux/MCU identity before acting.
Other component or E2E cases may be run independently. Adding one does not
implicitly change a scheduled profile; focused workflows remain available for reruns.

Peers, graphical sessions and real older update artifacts still require their
documented resource contracts. Missing requirements fail visibly. Collection
must work without hardware, and selection or passing framework tests alone does
not establish successful behavior on the device.

## What existing checks establish

| Area | Existing assertion | Further product behavior to assess |
| --- | --- | --- |
| Candidate installation and user update | Lab-managed write/readback; shipped updater, real updated-profile boots, user configuration/home/network persistence and corrupted-package rejection | Power loss during each update phase, resumability and the interactive FlipCTL update flow |
| MCU | Runtime CLI, embedded tests, resources, power and identity | Linux/installer-driven update when a writer is implemented |
| Linux initialization | Board-specific software-visible devices, bindings and values | Actual input, audio/video output and useful application actions |
| Compute and storage | Verified computation, memory/file integrity, health and continuity | Product performance budgets and prolonged operation |
| Wi-Fi STA | Band/security combinations, addressing, bound-interface traffic, roaming and credential changes; 256 KiB each way with SHA-256 against a reference before and after an access-point-side outage, with the link observed down and the same SSID/BSSID rejoined without an activation command | Additional peers, Wi-Fi loss/recovery beyond one band and security mode (2.4 GHz WPA2), outages longer than seconds, recovery of profiles the product owns rather than a test-owned NetworkManager profile, recovery without scan requests, a router-side digest, and concurrent STA/AP |
| Ethernet | Bidirectional workload and runtime health | Routed/bridged client traffic, DHCP/DNS, isolation and transparency |
| USB | Composite enumeration, link descriptions, own reboot recovery and finite NCM traffic with a configured peer | The declared adapter uplink/forwarding path and reconnect addressing |

## Interpreting added feature scenarios

Follow [network functional checks](../automation/network-functions.md) and
[product functional checks](../automation/product-functions.md) for commands,
resource inputs, runtime applicability, cleanup and explicit remaining gaps.
Keep separate verdicts for:

- USB NCM host-to-device communication and USB Network Adapter forwarding;
- a client transferring to an already active AP and creating/reconfiguring that AP;
- Slint FlipCTL and the Kodi service of the TV Media Box profile;
- a Linux update transaction and booting the resulting system;
- programmatically processed input and the physical buttons/display;
- launching Kodi and reference media playback with measured video/audio output.

## Improving coverage

Prioritize complete user actions and their negative/recovery paths. Each new
scenario needs a concrete oracle: transferred payload and checksum, actual
mounted profile identity, a process starting/exiting, persistent user data, or
observed output. Merely accepting a command is not that oracle.

For disruptive scenarios, use a dedicated test-owned profile/app and an
independent management path. Check cleanup against initial state, not only the
exit code of a delete command. Restore the original state in a finalizer and
report cleanup failure even when the main action already failed.

Keep runtime smoke and standalone feature selections available for focused work;
the complete qualification also includes those new functional scenarios in its
mandatory tail. Validate hardware, artifact and topology contracts before
interpreting a pass as evidence of the complete user action. Test fault isolation
with real pytest execution against fake resources; test physical effects and
transport paths on a real DUT.

## Documentation lifecycle

Keep behavior, commands, requirements and explicit coverage limits in this tree.
Keep run IDs, pass/fail totals, temporary addresses, captured UART output and
incident timelines in run artifacts or issue records. Link implementation
contracts to owning source files; do not use an old successful run as a standing
acceptance criterion. Firmware/table/compiler pins needed to reproduce an
operation are configuration inputs and remain versioned.
