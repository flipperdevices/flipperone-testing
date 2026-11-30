# USB-PD test framework

`flipperdevices/PD-usb-tests`: a pytest framework built on the Acroname
USB-C-Switch Pro (S110). Read its `README.md` first, then
`docs/bench-layout.md` and `bench.yaml` for the scenario at hand. It is a
separate environment from fo-lab: do not carry the topology or the equipment
of one into the other.

| Code | Role |
|---|---|
| `pdlab/switch.py`, `pdlab/bench.py` | BrainStem USB SDK connection and device ownership |
| `pdlab/rest.py` | BrainD REST transport |
| `pdlab/pdo.py`, `pdlab/pdlog.py` | Decoding of PDOs and PD events |
| `tools/swtui.py` | TUI with transport selection |
| `tools/bench_status.py`, `tools/swctl.py`, `tools/pdsniff.py` | Observation, control and sniffing from the command line |

## One owner of the USB device

A BrainStem SDK session takes the switch away from a running BrainD service.
When BrainD owns the USB device, use the REST transport; the USB connection
path checks for a running BrainD first and refuses instead of stealing the
device. Never open an SDK session next to BrainD to "just look".

## Limits that are easy to rediscover the hard way

These were established for the device and versions named in the repository's
README. They are not statements about every Acroname device.

- On BrainD 1.3.0 a REST `GET` of `usb/0/portMode/<n>` does not read: it
  writes the port-mode bitmap and can switch off lines and power.
  `RestSwitch.port_mode()` therefore refuses on purpose. Do not explore this
  route by trying arguments against live equipment.
- On switch firmware 44.0.5 the PowerDelivery getters and PD injection answer
  `UNIMPLEMENTED`, and a successful reply to a VDM request does not mean a
  message was sent. The PD sniffer works. Real injection needs a second
  instrument with a PD controller, so do not design a test around a capability
  of a different Acroname device.

## Checks

`pytest.ini` deselects hardware tests by default (`-m "not hw"`), so a plain
`pytest` run is offline. `-m hw` talks to live equipment and is subject to the
ownership rule above.
