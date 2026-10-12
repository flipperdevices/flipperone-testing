# fo-lab-sandbox
Sandbox for the fo-lab prototype (fake Flipper One lab runners)

## Independent Linux and MCU tests

Two manually dispatched workflows request different configurations from
`fone-lab`. Each leases one real DUT, prepares its state and runs only its own
suite plus the common lease checks. Both save `ready.json` and JUnit results.

| Workflow file | Test file | State | Requested UARTs | Requested USB |
| --- | --- | --- | --- | --- |
| [test-linux.yml](.github/workflows/test-linux.yml) | [test_linux.py](tests/preparation/test_linux.py) | `linux` (SSH ready) | `cpu-console,mcu-cli,probe-cli` | `dut` |
| [test-mcu.yml](.github/workflows/test-mcu.yml) | [test_mcu.py](tests/preparation/test_mcu.py) | `mcu` or `mcu-standalone` | `cpu-console,mcu-cli,mcu-log,probe-cli` | `probe` |

Run them separately from GitHub Actions → **test-linux** / **test-mcu** →
**Run workflow**, or from a checkout containing these workflows on GitHub:

```sh
gh workflow run test-linux.yml
gh workflow run test-mcu.yml -f mcu_state=mcu
gh workflow run test-mcu.yml -f mcu_state=mcu-standalone
```

`mcu` leaves CPU power unchanged. `mcu-standalone` shuts Linux down and stops
the CPU app; the test verifies this through the MCU CLI. Linux tests check the
kernel and rootfs build over SSH; MCU tests check `device_info`. The common
tests verify the baseline, prepared state, updated lease, DUT count and exact
UART/USB selections. Missing required interfaces or failed checks fail the job.

Edit `container.env` in each workflow to change its resource request. Managed
preparation requires `cpu-console,mcu-cli,probe-cli` in **both** workflows.
`FO_STATE` is passed explicitly to `fo state`; the environment variable alone
does not prepare a DUT. An empty or omitted `FO_UARTS` / `FO_USB` means all
available resources. USB selections are explicit so the Linux job receives
the DUT port and the MCU job receives the probe port. State-only preparation
does not need to flash either component.

Inside an already leased job container, the test files can also be run separately:

```sh
export FO_SUITE=linux FO_STATE=linux
fo state dut0 "$FO_STATE" --report ready.json
pytest tests/preparation/test_contract.py tests/preparation/test_linux.py -v -s --lg-env "$(fo labgrid-env)"

export FO_SUITE=mcu FO_STATE=mcu
fo state dut0 "$FO_STATE" --report ready.json
pytest tests/preparation/test_contract.py tests/preparation/test_mcu.py -v -s --lg-env "$(fo labgrid-env)"
```

One physical DUT serves these workflows in turn. After each lease the stand
restores its baseline; fone01 currently reinstalls firmware and resets data
even after state-only tests. Different firmware versions are requested through
`fo prepare` and a pinned manifest (see `managed-firmware.yml`).

## Combined acceptance workflows

`managed-state` is a manually dispatched acceptance workflow on `fone-lab`.
Its MCU and Linux jobs lease the real DUT in turn, call `fo state`, verify the
runtime identity and run a strict CLI/SSH check. `ready.json` is saved for each
suite. The current stand baseline is MCU `93d73772` and Linux rootfs `1178`/Desktop.
Its MCU job requests `mcu-standalone`, then returns to Linux in the same lease
to verify the transition. The independent workflows above each run one suite.

For jobs that install other versions, first `fo upload` the pinned artifacts,
then `fo prepare dut0 --manifest versions.json --state mcu|linux`.
This additionally needs a qualified programmer and cached restoration baseline
in the lab host configuration. The state acceptance workflow does not flash.

Workflows use `actions/checkout@v7` and `actions/upload-artifact@v7`, whose
runtime is Node.js 24. The stand runner `2.337.0` already includes Node 24.
The UART permission check opens the path advertised in the lease manifest;
with capture enabled this is a `logged-*` PTY. The physical UART is owned
by the capture broker. Non-leased raw and logged MCU CLI paths must remain
inaccessible to a CPU-console-only job.
