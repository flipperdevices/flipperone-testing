# Charging Measurements

Measure charging on a Flipper One: full charge cycles with the
[charge-cycle tool](#charge-cycle-tool), and the charging checks around them
(load while charging, charge thresholds, external load) by the [method](#charging-checks) below.
Use them to compare a new build or hardware change with a previous run.
First used for [flipperone-system-testing#68](https://github.com/flipperdevices/flipperone-system-testing/issues/68).

## Charge-cycle tool

Discharges on battery, rests, then charges to termination, while logging the charger and battery gauge.

| Script | Runs on | Purpose |
| --- | --- | --- |
| [`tools/charge_cycle.py`](../../tools/charge_cycle.py) | test host | Checks the device, starts the logger, switches the charger for each phase, then fetches the data and prints a summary per charge. `summary` compares runs side by side. |
| [`tools/charge_cycle_logger.py`](../../tools/charge_cycle_logger.py) | device, as root (copied there by `charge_cycle.py`) | Logger. One CSV row every 10s from the charger and gauge sysfs and the charger's ADC and status registers, and every 60s the gauge's own registers. Runs the discharge load. Restores the charge thresholds on exit. |

The logger runs on the device under systemd, so the run continues if the test host
loses its SSH session. The test host only switches the charger and writes the phase.

### Setup

- The device runs a Linux build with `charge_control_start_threshold` and
  `charge_control_end_threshold` on `bq257xx-charger` (rootfs build 1615 or later),
  and has `stress-ng`.
- SSH to the device as `user`, with sudo. Set the password in `FONE_DUT_PASSWORD`.
  The test host needs `sshpass`. Host keys go to `~/.ssh/known_hosts.flipperone`.
- An Acroname USB-C-Switch: the USB-C charger on the common port, the device's USB-C port 1 on a mux channel.
  Install the `brainstem` Python package. Set `ACRO_SERIAL` (hex) if more than one switch is connected.
- Optional: a debug probe on the device, with `--probe-id`. The tool records the MCU log and starts Linux
  again if it goes down. It needs `f1.py` from flipperone-mcu-firmware (`scripts/agent_tools`);
  set `F1_TOOL` if that repository isn't cloned next to this one.

Results go to `$EVID`, by default `test-results/charge_cycle/`.

### Running

~~~sh
export FONE_DUT_PASSWORD=...
python3 tools/charge_cycle.py check 192.0.2.10                       # read-only readiness check
python3 tools/charge_cycle.py run control-unit@192.0.2.10:1 --low 15 --rounds 1
python3 tools/charge_cycle.py summary test-results/charge_cycle/control-unit-*/   # compare runs
~~~

`run` discharges to `--low` (default 15%) with `stress-ng --cpu 4 --cpu-load 60`,
rests for at least `--rest` minutes until the battery is at or below `--cool-to` (default 35°C),
then charges with no added load until the charger terminates. If the battery reaches `--emergency` (5%)
while resting, charging starts at once. A full cycle from 100% takes about 8 hours.
The exit status is 0 if every charge terminated. Other commands: `start` (logger only), `status`, `fetch` and `stop`.

Run long tests under `systemd-run --user`, so they keep running after you log out.

### Output

Each run is a folder `NAME-YYYYMMDD-HHMMSS` with:

- `log.csv`: one row per sample. Columns starting with `bat_` and `chg_` are sysfs;
  `c_` are charger registers (`c_ibat_mA`, `c_ibus_mA`, `c_vbus_mV`, `c_tdie_C`, `c_ichg_mA`, `c_chg_stat`, raw status bytes `c_r1B` to `c_r21`);
  `g_` are gauge registers (`g_batstat` is BatteryStatus in hex; bit 0x20 is full charge).
  The `phase` column is `discharge_rN`, `rest_rN`, `charge_rN` or `hold_rN`.
- `events.log`: phase changes, load on and off, warnings.
- `meta.json`: build, kernel, logger arguments, charger register dump at start, gauge identity.
- `summary.md`: per-charge metrics, as printed by `summary`. The main ones are minutes to the gauge's full-charge
  flag and to charger termination, mean battery current in the constant-current stage, the lowest charge current setting,
  battery power over input power, and peak temperatures.

The test host also writes a `charge_cycle-*.log` and, with a probe, an MCU log.

### Cautions

- The logger never reads charger registers 0x22 to 0x27: reading them clears the fault and status flags.
- Compare charges that start at a similar battery temperature. The kernel lowers the charge current as the
  battery warms above about 39°C, and the charger suspends charging at 45°C.
- The device must not be left on battery after a run: a fully discharged device may not boot again
  from 5V USB alone. `run` always leaves the charger connected.

## Charging checks

These use the same setup and logger. Start the logger alone with
`python3 tools/charge_cycle.py start NAME@HOST`, mark each step in its phase file
(`echo PHASE | sudo tee /home/user/charge_cycle/phase` on the device; the load runs only in phases
starting with `discharge`), switch the charger with the USB-C-Switch, and fetch and stop the logger
with `fetch` and `stop` when done.

| Check | Procedure | Record |
| --- | --- | --- |
| Charging with no added load | Start part charged with the battery at 38°C or below; charge 12 minutes | Mean battery current, input and battery power, charger temperature |
| Charging under load | Then 18 minutes with `stress-ng --cpu 0 --cpu-load 100`; stop the load at 45°C battery temperature | Battery current while charging; time, charge level and temperature when the charger enters the thermistor warm zone (`c_r1F` bit 1) |
| End threshold | Write `charge_control_end_threshold` below the charge level with the charger connected, then 100 | Charging stops, then resumes |
| Start threshold | Unplug; set start and end around the charge level; plug in. Once below start, once between start and end | Charges below start; doesn't charge between; stops at end |
| Invalid thresholds | Write 101 and -1 to each; end below start; start above end | Refused with an error; thresholds unchanged |
| External load | A USB-C load of about 7W on port 2: on battery, then with the charger on port 1 | Battery current with and without the load; input and battery power while charging; dropouts |

Restore the thresholds to start 79 and end 100 afterwards.
Record the hardware revision, Linux build, gauge image, MCU firmware, battery cycle count,
charger and room conditions with the results.
