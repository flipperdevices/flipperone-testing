#!/usr/bin/env python3
"""Full charge cycles on one Flipper One, with the charger switched by an Acroname USB-C-Switch.

Cabling: the USB-C charger on the switch's common port, the device's USB-C port 1
on mux channel CH.

  charge_cycle.py check   HOST                 read-only: build, threshold files, registers, stress-ng
  charge_cycle.py run     NAME@HOST:CH [opts]  start the logger, run --rounds cycles, fetch, summarise
  charge_cycle.py start   NAME@HOST           start only the logger (phase idle), for checks by hand
  charge_cycle.py status  HOST                 logger unit state, last events and last row
  charge_cycle.py fetch   HOST                 copy the device's runs to $EVID
  charge_cycle.py stop    HOST                 stop the logger (thresholds restored)
  charge_cycle.py summary RUN_DIR...           per-charge metrics, one column per charge

Each round: discharge on battery with the charger off and a stress-ng load to --low,
rest with the charger off and no load until the battery is at or below --cool-to C,
then charge with no added load until the charger terminates, then --hold min on the
charger. The logger (charge_cycle_logger.py) runs on the device and records every 10 s;
this script only switches the charger and sets the logger's phase. At the end the run is
fetched and each charge summarised. Exit status 0 if every charge
terminated, 1 if one timed out or the run was cut short.

Requirements: Linux build with charge_control_{start,end}_threshold on bq257xx-charger
(rootfs 1615 or later) and stress-ng on the device; sshpass and the brainstem package on
the test host; an Acroname USB-C-Switch. Optional: a debug probe (--probe-id) for the MCU
log and restarting Linux if it goes down.

Environment: FONE_DUT_PASSWORD (device password, account "user"), ACRO_SERIAL (hex,
when several switches are connected), EVID (output, default test-results/charge_cycle),
F1_TOOL (flipperone-mcu-firmware scripts/agent_tools/f1.py, for --probe-id).

Output, one folder per run in $EVID: log.csv (a row every 10 s: bat_/chg_ sysfs,
c_ charger registers, g_ gauge registers; g_batstat bit 0x20 is the gauge's full-charge
flag), events.log, meta.json (build, charger registers, gauge identity) and summary.md:
minutes to 100%, to the gauge full-charge flag and to charger termination, mean
constant-current battery current, lowest charge current setting, battery/input power
and peak temperatures.

Compare charges that start at a similar battery temperature: the kernel lowers the
charge current as the battery warms above about 39 C, and the charger suspends charging
at 45 C. The run always ends with the charger connected: a fully discharged device may
not boot again from 5 V USB alone.

  export FONE_DUT_PASSWORD=...
  python3 tools/charge_cycle.py run control-unit@192.0.2.10:1 --low 15
  python3 tools/charge_cycle.py summary test-results/charge_cycle/control-unit-*/
"""
import argparse, json, os, re, shlex, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
EVID = os.environ.get("EVID", os.path.join(REPO, "test-results", "charge_cycle"))
SERIAL = int(os.environ.get("ACRO_SERIAL", "0"), 16)  # 0: find the one switch connected
PORT = 0  # the switch's common port
REMOTE = "/home/user/charge_cycle"
LOGGER = "/home/user/charge_cycle_logger.py"
UNIT = "charge-cycle-logger"
SSHOPT = ["-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR", "-o", "StrictHostKeyChecking=accept-new",
          "-o", f"UserKnownHostsFile={os.path.expanduser('~/.ssh/known_hosts.flipperone')}"]
F1 = os.environ.get("F1_TOOL", os.path.join(os.path.dirname(REPO), "flipperone-mcu-firmware",
                                            "scripts", "agent_tools", "f1.py"))
LOG = None


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}"
    print(line, flush=True)
    if LOG:
        LOG.write(line + "\n"); LOG.flush()


def f(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


class Device:
    def __init__(self, host, name=None, ch=None):
        self.host, self.name, self.ch = host, name, ch
        self.lost_since = None
        self.want = None

    def ssh(self, cmd, timeout=40, stdin=None):
        return subprocess.run(["sshpass", "-e", "ssh", *SSHOPT, f"user@{self.host}", cmd], input=stdin,
                              capture_output=True, text=True, timeout=timeout)

    def sudo(self, cmd, timeout=40):
        # password on stdin, so it never appears in a command line on the device
        return self.ssh(f"sudo -S -p '' sh -c {shlex.quote(cmd)}", timeout, stdin=os.environ["SSHPASS"] + "\n")

    def start_logger(self, extra):
        subprocess.run(["sshpass", "-e", "scp", *SSHOPT, "-q", os.path.join(HERE, "charge_cycle_logger.py"),
                        f"user@{self.host}:{LOGGER}"], check=True, timeout=60)
        if self.sudo(f"systemctl is-active {UNIT}").stdout.strip() == "active":
            sys.exit(f"{self.name}: the logger is already running; stop it first")
        self.phase("idle")
        # enabled unit: if Linux restarts, the logger comes back and carries on in the current phase
        unit = ("[Unit]\nDescription=Flipper One charge test logger\nAfter=multi-user.target\n"
                f"[Service]\nExecStart=/usr/bin/python3 {LOGGER} --out {REMOTE} "
                f"--name {self.name} {extra}\nKillSignal=SIGTERM\nTimeoutStopSec=60\nRestart=on-failure\n"
                "RestartSec=30\n[Install]\nWantedBy=multi-user.target\n")
        r = self.sudo(f"printf '{unit}' > /etc/systemd/system/{UNIT}.service && systemctl daemon-reload "
                      f"&& systemctl enable --now {UNIT} && sync")
        if r.returncode:
            sys.exit(f"{self.name}: logger start failed: {r.stderr.strip()}")

    def stop_logger(self):
        return self.sudo(f"systemctl disable --now {UNIT} 2>/dev/null || systemctl stop {UNIT}; "
                         f"rm -f /etc/systemd/system/{UNIT}.service; systemctl daemon-reload; "
                         f"rm -f {REMOTE}/phase", timeout=90)

    def phase(self, ph):
        """Set the logger's phase; on failure keep it and retry at every poll."""
        self.want = ph
        try:
            ok = self.sudo(f"mkdir -p {REMOTE} && echo {ph} > {REMOTE}/phase", timeout=30).returncode == 0
        except subprocess.TimeoutExpired:
            ok = False
        self.synced = ok
        if not ok:
            log(f"WARN {self.name}: could not set phase {ph}; will retry")
        return ok

    def last(self):
        r = self.ssh(f"python3 {LOGGER} --last --out {REMOTE}", timeout=30)
        if r.returncode:
            raise RuntimeError(r.stderr.strip() or f"rc {r.returncode}")
        return json.loads(r.stdout)

    def fetch(self, run=None):
        """Copy one run folder (by name), or every run on the device, into EVID."""
        os.makedirs(EVID, exist_ok=True)
        src = f"{REMOTE}/{run}" if run else f"{REMOTE}/."
        subprocess.run(["sshpass", "-e", "scp", *SSHOPT, "-q", "-r", f"user@{self.host}:{src}", EVID + "/"],
                       check=True, timeout=600)


class Probe:
    """Debug probe on the device: MCU log, and starting Linux again if it goes down."""

    def __init__(self, dev, pid, entry):
        self.dev, self.entry, self.left, self.last_try = dev, entry, 3, 0
        self.env = dict(os.environ, F1_PROBE=pid)
        self.logp = None

    def f1(self, *args, timeout=60):
        try:
            r = subprocess.run(["python3", F1, *args], capture_output=True, text=True, timeout=timeout, env=self.env)
            return r.returncode, (r.stdout + r.stderr).strip()
        except subprocess.TimeoutExpired:
            return -1, "timeout"

    def state(self):
        rc, out = self.f1("linux", "state", "--json", timeout=20)
        try:
            return json.loads(out.splitlines()[-1])["data"]["state"]
        except Exception:
            return f"unknown ({out[-120:]})"

    def start_log(self):
        path = os.path.join(EVID, f"mcu-log-{self.dev.name}-{time.strftime('%Y%m%d-%H%M%S')}.txt")
        self.logp = subprocess.Popen(["python3", F1, "log", "--out", path], env=self.env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log(f"{self.dev.name}: MCU log -> {path}")

    def stop_log(self):
        if self.logp:
            self.logp.terminate()

    def recover(self):
        """Called while the device is unreachable. True if it should be reachable again."""
        if time.time() - self.last_try < 120:
            return False
        self.last_try = time.time()
        st = self.state()
        log(f"{self.dev.name}: probe says linux state = {st}")
        if st.startswith("up"):
            rc, out = self.f1("host", "hostname -I", timeout=30)
            ips = re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", out)
            if ips and ips[0] != self.dev.host:
                log(f"{self.dev.name}: address changed {self.dev.host} -> {ips[0]}")
                self.dev.host = ips[0]
                return True
            return False
        if (st == "off" or st.startswith("powered, no shell")) and self.left > 0:
            self.left -= 1
            if st != "off":
                self.f1("linux", "stop", "--hard", timeout=30)
            log(f"{self.dev.name}: Linux is down: starting it through the probe ({self.left} restarts left)")
            rc, out = self.f1("linux", "start", "--entry", str(self.entry), timeout=200)
            log(f"{self.dev.name}: linux start rc={rc}: {out.splitlines()[-1] if out else ''}")
            return rc == 0
        return False


class Switch:
    def __init__(self):
        import brainstem
        from brainstem.stem import USBCSwitch
        serial = SERIAL
        if not serial:  # serial 0 doesn't connect on brainstem 2.x: find the switch by model
            models = {getattr(brainstem.defs, k) for k in ("MODEL_USB_C_SWITCH", "MODEL_USB_C_SWITCH_PRO")
                      if hasattr(brainstem.defs, k)}
            found = [m.serial_number for m in brainstem.discover.findAllModules(brainstem.link.Spec.USB)
                     if m.model in models]
            if len(found) != 1:
                sys.exit(f"found {len(found)} USB-C-Switches: set ACRO_SERIAL")
            serial = found[0]
        self.s = USBCSwitch()
        err = self.s.discoverAndConnect(brainstem.link.Spec.USB, serial)
        if err:
            sys.exit(f"cannot connect to the USB-C-Switch {serial:#x}: error {err}")
        self.on = None

    def connect(self, ch):
        u, m = self.s.usb, self.s.mux
        u.setPortDisable(PORT)
        time.sleep(2)
        if m.getChannel().value != ch:
            m.setChannel(ch)
        if m.getEnable().value != 1:
            m.setEnable(1)
        time.sleep(0.5)
        u.setPortEnable(PORT)
        self.on = ch
        log(f"charger on channel {ch} (read back ch{m.getChannel().value} en={m.getEnable().value})")

    def off(self):
        self.s.usb.setPortDisable(PORT)
        self.on = None
        log("charger off")


def poll(dev, probe):
    err = None
    for _ in range(3):
        try:
            r = dev.last()
            if dev.lost_since:
                log(f"{dev.name}: reachable again after {(time.time() - dev.lost_since) / 60:.1f} min")
            dev.lost_since = None
            if not getattr(dev, "synced", True):
                dev.phase(dev.want)
            return r
        except Exception as e:
            err = e
            time.sleep(5)
    if not dev.lost_since:
        dev.lost_since = time.time()
        log(f"WARN {dev.name}: unreachable ({err}); the logger keeps running on the device")
    if probe and time.time() - dev.lost_since > 180 and probe.recover():
        for _ in range(12):
            try:
                r = dev.last()
                log(f"{dev.name}: back after {(time.time() - dev.lost_since) / 60:.1f} min")
                dev.lost_since = None
                dev.phase(dev.want)
                return r
            except Exception:
                time.sleep(15)
    return None


def cycle(a, sw, dev, probe):
    """--rounds full cycles. Returns True if every charge terminated."""
    ok = True
    for r in range(1, a.rounds + 1):
        # discharge, charger off; the logger runs the load and stops it at --low
        dev.phase(f"discharge_r{r}")
        sw.off()
        t0 = time.time()
        log(f"round {r}: discharge to {a.low}%")
        while True:
            time.sleep(a.poll)
            rb = poll(dev, probe)
            if rb is None:
                if dev.lost_since and time.time() - dev.lost_since > a.lost * 60:
                    log(f"WARN round {r}: device lost for {a.lost} min while on battery: charging")
                    ok = False
                    break
                continue
            cap = f(rb.get("bat_capacity"))
            if rb.get("chg_online") == "1":
                log(f"WARN {dev.name}: charger online while it should be off")
            if cap is not None and cap <= a.low:
                log(f"round {r}: {cap:.0f}% after {(time.time() - t0) / 60:.0f} min")
                break
            if time.time() - t0 > a.discharge_timeout * 60:
                log(f"WARN round {r}: discharge timeout at {cap}%")
                break
        # rest, charger off, no load: at least --rest min, then until the battery is at or below
        # --cool-to C so charges start at a similar temperature; at most --rest-max min
        dev.phase(f"rest_r{r}")
        log(f"round {r}: rest, at least {a.rest} min, until battery <= {a.cool_to} C (max {a.rest_max} min)")
        t0, temp, rb = time.time(), None, None
        while True:
            time.sleep(a.poll)
            rb = poll(dev, probe) or rb
            if rb:
                t = f(rb.get("bat_temp"))
                if t is not None and -400 <= t <= 1000:   # dC; anything else is a bad bus read
                    temp = t / 10
                if f(rb.get("bat_capacity"), 100) <= a.emergency:
                    log(f"round {r}: {rb.get('bat_capacity')}% during rest, charging now at {temp} C")
                    break
            waited = (time.time() - t0) / 60
            if waited >= a.rest and temp is not None and temp <= a.cool_to:
                log(f"round {r}: battery {temp:.1f} C after {waited:.0f} min, {rb.get('bat_capacity') if rb else '?'}%")
                break
            if waited >= a.rest_max:
                log(f"WARN round {r}: battery still {temp} C after {a.rest_max} min, charging anyway")
                break
        # charge, no added load, until the charger terminates
        dev.phase(f"charge_r{r}")
        sw.connect(dev.ch)
        t0, done_t, online = time.time(), None, False
        log(f"round {r}: charge")
        while True:
            time.sleep(a.poll)
            rb = poll(dev, probe)
            if rb:
                if not online and rb.get("chg_online") == "1":
                    online = True
                    log(f"{dev.name}: on power after {time.time() - t0:.0f} s, pd {rb.get('pd_voltage_now')} uV "
                        f"max {rb.get('pd_current_max')} uA, iindpm {rb.get('c_iindpm_mA')} mA, {rb.get('bat_capacity')}%")
                if not online and time.time() - t0 > 90:
                    log(f"WARN {dev.name}: charger not online 90 s after switching; switching again")
                    sw.connect(dev.ch); t0 = time.time()
                    continue
                st = rb.get("c_chg_stat")
                if done_t is None and online and time.time() - t0 > 120 and \
                        (st == "done" or rb.get("chg_status") == "Full"):
                    done_t = time.time()
                    log(f"round {r}: charge done after {(done_t - t0) / 60:.1f} min at {rb.get('bat_capacity')}%")
                    dev.phase(f"hold_r{r}")
            if done_t is None and time.time() - t0 > a.charge_timeout * 60:
                log(f"WARN round {r}: charge timeout after {a.charge_timeout} min")
                ok = False
                done_t = time.time() - a.hold * 60
            if done_t and time.time() - done_t >= a.hold * 60:
                break
    return ok


# ---- per-charge metrics -----------------------------------------------------

def phases(rows):
    out = {}
    for r in rows:
        if r["phase"].startswith("charge_"):
            out.setdefault((r["cycle"], r["phase"]), []).append(r)
    return out


def summ(rows):
    t = [f(r["t_s"]) for r in rows]
    t0 = t[0]
    cap = [f(r["bat_capacity"]) for r in rows]
    s = {"start SoC %": cap[0], "end SoC %": cap[-1], "duration min": (t[-1] - t0) / 60}
    for lvl in (80, 90, 100):
        hit = next((ti for ti, c in zip(t, cap) if c is not None and c >= lvl), None)
        started_below = cap[0] is not None and cap[0] < lvl
        s[f"min to {lvl}%"] = None if hit is None or not started_below else (hit - t0) / 60
    # gauge full charge: BatteryStatus FC bit (0x20), set when the gauge sees current below its taper limit
    fc = next((r for r in rows if r.get("g_batstat") and int(r["g_batstat"], 16) & 0x20), None)
    s["min to gauge full flag"] = None if fc is None else (f(fc["t_s"]) - t0) / 60
    s["charger Ibat at full flag mA"] = None if fc is None else f(fc["c_ibat_mA"])
    done = next((i for i, r in enumerate(rows) if r.get("c_chg_stat") == "done"), None)
    s["min to termination"] = None if done is None else (t[done] - t0) / 60
    s["charger Ibat before termination mA"] = f(rows[done - 1]["c_ibat_mA"]) if done else None
    ichg = [f(r.get("c_ichg_mA")) for r in rows if f(r.get("c_ichg_mA")) is not None]
    s["lowest ICHG setting mA"] = min(ichg) if ichg else None
    dt = [b - a for a, b in zip(t, t[1:])] + [0]
    for st in ("fast_cc", "taper_cv", "topoff"):
        s[f"{st} min"] = sum(d for d, r in zip(dt, rows) if r.get("c_chg_stat") == st) / 60
    cc = [r for r in rows if r.get("c_chg_stat") == "fast_cc"]
    ib = [f(r["c_ibat_mA"]) for r in cc if f(r["c_ibat_mA"]) is not None]
    s["CC mean Ibat mA"] = sum(ib) / len(ib) if ib else None
    pin, pbat = [], []
    for r in cc:
        vb, ibu, vba, iba = (f(r.get(k)) for k in ("c_vbus_mV", "c_ibus_mA", "c_vbat_mV", "c_ibat_mA"))
        if None not in (vb, ibu, vba, iba):
            pin.append(vb * ibu / 1e6); pbat.append(vba * iba / 1e6)
    s["CC mean Pin W"] = sum(pin) / len(pin) if pin else None
    s["CC mean Pbat W"] = sum(pbat) / len(pbat) if pbat else None
    s["CC Pbat/Pin"] = s["CC mean Pbat W"] / s["CC mean Pin W"] if pin and s["CC mean Pin W"] else None
    e = 0.0
    for d, r in zip(dt, rows):
        vba, iba = f(r.get("c_vbat_mV")), f(r.get("c_ibat_mA"))
        if vba is not None and iba is not None and iba > 0:
            e += vba * iba / 1e6 * d / 3600
    s["energy into battery Wh"] = e
    for k, name in (("c_tdie_C", "max charger die C"), ("bat_temp", "max battery C"),
                    ("soc_temp_max_C", "max SoC C")):
        v = [f(r.get(k)) for r in rows if f(r.get(k)) is not None]
        if k == "bat_temp":
            v = [x / 10 for x in v]
        s[name] = max(v) if v else None
    for k, name in (("chg_input_current_regulation_active", "IINDPM samples"),
                    ("chg_input_voltage_regulation_active", "VINDPM samples"),
                    ("chg_thermal_regulation_active", "thermal reg samples")):
        s[name] = sum(1 for r in rows if r.get(k) == "1")
    for k in ("g_safety_status", "g_pf_status", "g_batstat"):
        vals = sorted({r.get(k) for r in rows if r.get(k)})
        s[f"{k} seen"] = " ".join(vals) if vals else ""
    return s


def fmt(v):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.2f}" if abs(v) < 10 else f"{v:.1f}"
    return str(v)


def table(run_dirs):
    """Markdown table, one column per charge phase of each run."""
    import csv
    cols = {}
    for d in run_dirs:
        p = os.path.join(d, "log.csv") if os.path.isdir(d) else d
        rows = list(csv.DictReader(open(p)))
        name = os.path.basename(os.path.dirname(os.path.abspath(p)))
        for (_, ph), rs in phases(rows).items():
            cols[f"{name} {ph}" if len(run_dirs) > 1 else ph] = summ(rs)
    if not cols:
        return "no charge phases found\n"
    keys = list(next(iter(cols.values())))
    out = "| metric | " + " | ".join(cols) + " |\n|---|" + "---|" * len(cols) + "\n"
    for k in keys:
        out += f"| {k} | " + " | ".join(fmt(cols[c].get(k)) for c in cols) + " |\n"
    return out


def check(dev):
    print(dev.ssh('grep -E "^BUILD_ID" /etc/os-release; uname -r').stdout, end="")
    r = dev.sudo(
        "C=/sys/class/power_supply/bq257xx-charger; "
        "for f in charge_control_start_threshold charge_control_end_threshold constant_charge_voltage_max "
        "constant_charge_current_max status; do printf '%-32s %s\\n' $f \"$(cat $C/$f 2>/dev/null || echo MISSING)\"; done; "
        "G=$(ls -d /sys/class/power_supply/bq28z* | head -1); echo gauge $G; "
        "printf '%-32s %s\\n' gauge_vmax \"$(cat $G/constant_charge_voltage_max)\" capacity \"$(cat $G/capacity)\"; "
        "echo regmap range: $(cat /sys/kernel/debug/regmap/2-006b/range 2>/dev/null || echo MISSING); "
        "command -v stress-ng >/dev/null && echo stress-ng ok || echo stress-ng MISSING; "
        f"echo logger: $(systemctl is-active {UNIT} 2>/dev/null)")
    print(r.stdout + r.stderr, end="")
    return 0 if r.returncode == 0 and "MISSING" not in r.stdout else 1


def main():
    global LOG
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["check", "run", "start", "status", "fetch", "stop", "summary"])
    ap.add_argument("target", nargs="+", help="HOST; NAME@HOST:CH for run; NAME@HOST for start; run folders for summary")
    ap.add_argument("--rounds", type=int, default=1, help="full cycles")
    ap.add_argument("--low", type=int, default=15, help="discharge to this %%")
    ap.add_argument("--load-cmd", default="stress-ng --cpu 4 --cpu-load 60", help="discharge load on the device")
    ap.add_argument("--rest", type=float, default=15, help="minimum rest min before charging")
    ap.add_argument("--cool-to", type=float, default=35, help="rest until the battery is at or below this C")
    ap.add_argument("--rest-max", type=float, default=120, help="charge anyway after this many min of rest")
    ap.add_argument("--emergency", type=int, default=5, help="charge at once if the battery reaches this %% at rest")
    ap.add_argument("--discharge-timeout", type=float, default=600, help="min")
    ap.add_argument("--charge-timeout", type=float, default=360, help="min")
    ap.add_argument("--hold", type=float, default=10, help="min on the charger after termination")
    ap.add_argument("--poll", type=float, default=30, help="s between checks")
    ap.add_argument("--lost", type=float, default=40, help="min unreachable on battery before charging anyway")
    ap.add_argument("--probe-id", help="debug probe ID (4 hex digits): MCU log and restarting Linux")
    ap.add_argument("--probe-entry", default="Desktop", help="boot entry for a probe restart")
    ap.add_argument("--keep-logger", action="store_true", help="leave the logger running after the run")
    a = ap.parse_args()

    if a.cmd == "summary":
        print(table(a.target), end="")
        return
    a.target = a.target[0]
    if os.environ.get("FONE_DUT_PASSWORD"):
        os.environ.setdefault("SSHPASS", os.environ["FONE_DUT_PASSWORD"])
    if "SSHPASS" not in os.environ:
        sys.exit("set FONE_DUT_PASSWORD to the device password")

    if a.cmd == "start":
        name, _, host = a.target.partition("@")
        if not (name and host):
            sys.exit("start needs NAME@HOST")
        dev = Device(host, name)
        dev.start_logger(f'--low {a.low} --load-cmd "{a.load_cmd}"')
        print(f"logger started on {host}; set the phase in {REMOTE}/phase")
        return
    if a.cmd != "run":
        dev = Device(a.target)
        if a.cmd == "check":
            sys.exit(check(dev))
        if a.cmd == "status":
            r = dev.sudo(f"echo logger: $(systemctl is-active {UNIT}); python3 {LOGGER} --status --out {REMOTE}")
            print(r.stdout + r.stderr, end="")
        elif a.cmd == "fetch":
            dev.fetch(); print(f"fetched to {EVID}")
        elif a.cmd == "stop":
            r = dev.stop_logger(); print(r.stdout + r.stderr, end="")
        return

    m = re.fullmatch(r"([\w.-]+)@([\w.:-]+):(\d+)", a.target)
    if not m:
        sys.exit("run needs NAME@HOST:CH")
    dev = Device(m[2], m[1], int(m[3]))
    os.makedirs(EVID, exist_ok=True)
    LOG = open(os.path.join(EVID, f"charge_cycle-{dev.name}-{time.strftime('%Y%m%d-%H%M%S')}.log"), "a")
    probe = None
    if a.probe_id:
        probe = Probe(dev, a.probe_id, a.probe_entry)
        st = probe.state()
        if not st.startswith("up"):
            sys.exit(f"probe {a.probe_id} says linux state = {st}")
    sw = Switch()
    if check(dev):
        sys.exit("device check failed")
    if probe:
        probe.start_log()
    dev.start_logger(f'--low {a.low} --load-cmd "{a.load_cmd}"')
    log(f"{dev.name}: logger started; {a.rounds} round(s), low {a.low}%, channel {dev.ch}")
    time.sleep(15)
    ok, run_dir = False, None
    try:
        ok = cycle(a, sw, dev, probe)
        log("all rounds done" if ok else "rounds done with warnings")
    except KeyboardInterrupt:
        log("interrupted")
    finally:
        if sw.on is None:
            sw.connect(dev.ch)
        dev.phase("idle")
        try:
            run_dir = os.path.join(EVID, os.path.basename(dev.last()["_dir"]))
        except Exception as e:
            log(f"WARN could not read the run folder: {e}")
        if not a.keep_logger:
            dev.stop_logger()
            log(f"{dev.name}: logger stopped, thresholds restored; charger stays on")
        if probe:
            probe.stop_log()
    if run_dir:
        dev.fetch(os.path.basename(run_dir))
    else:
        dev.fetch()
    if run_dir and os.path.isdir(run_dir):
        md = table([run_dir])
        with open(os.path.join(run_dir, "summary.md"), "w") as fh:
            fh.write(md)
        print(md, end="")
        log(f"run data and summary in {run_dir}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
