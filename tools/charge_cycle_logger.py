#!/usr/bin/env python3
"""Charge test logger for Flipper One, run on the device by tools/charge_cycle.py.

Runs ON THE DEVICE as root under a systemd unit, so a dropped SSH session
does not stop it. Needs a kernel with the charge thresholds on
bq257xx-charger (rootfs build 1615+).

Every --interval s one CSV row: gauge + charger sysfs, charger ADC and status
registers (regmap debugfs, never the clear-on-read flag registers 0x22-0x27),
and every --gauge-interval s the gauge's own registers and MAC status words
over I2C_RDWR. Every write is fsync'd: a hard reset loses nothing logged.

The phase comes from OUT/phase, written by the test rig. A stress-ng load
(--load-cmd) runs only in phases starting with "discharge", and stops at
--low %, below --vmin mV, or above --tmax C (back on 2 C lower). The end
threshold is set to 100 at start; on exit (normal, error, SIGTERM) the
thresholds are put back as found and the load is stopped.
"""
import argparse, csv, ctypes, fcntl, glob, json, os, signal, struct, subprocess, sys, time

PSY = "/sys/class/power_supply"
CHG = f"{PSY}/bq257xx-charger"
REGMAP = "/sys/kernel/debug/regmap/2-006b"
GAUGE_BUS, GAUGE_ADDR = 2, 0x55
FLAG_REGS = range(0x22, 0x28)          # clear on read: never touch
CHG_STAT = ["not_charging", "trickle", "precharge", "fast_cc", "taper_cv", "rsvd5", "topoff", "done"]

stop_requested = False


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def rd(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def wr(path, val):
    with open(path, "w") as f:
        f.write(str(val))


class Out:
    def __init__(self, d):
        os.makedirs(d, exist_ok=True)
        self.dir = d
        self.ev = open(os.path.join(d, "events.log"), "a")
        self.csvf = None
        self.w = None

    def event(self, msg):
        line = f"{now()} {msg}"
        print(line, flush=True)
        self.ev.write(line + "\n")
        self.ev.flush()
        os.fsync(self.ev.fileno())

    def row(self, r):
        if self.w is None:
            self.csvf = open(os.path.join(self.dir, "log.csv"), "a", newline="")
            self.w = csv.DictWriter(self.csvf, fieldnames=list(r.keys()), extrasaction="ignore")
            if self.csvf.tell() == 0:
                self.w.writeheader()
        self.w.writerow(r)
        self.csvf.flush()
        os.fsync(self.csvf.fileno())

    def json(self, name, obj):
        p = os.path.join(self.dir, name)
        with open(p, "w") as f:
            json.dump(obj, f, indent=1)
            f.flush()
            os.fsync(f.fileno())


# ---- charger registers through regmap debugfs --------------------------------

class Regmap:
    """Reads chosen BQ25792 registers via debugfs, seeking past the flag registers.

    The registers file has fixed-width lines, one per readable register, in
    the order the range file lists them; the driver reads exactly as many
    registers as fit in the read size, so the flag registers are never read.
    """

    def __init__(self, base):
        self.path = f"{base}/registers"
        self.regs = []
        for part in rd(f"{base}/range").split():
            a, _, b = part.partition("-")
            lo = int(a, 16)
            hi = int(b, 16) if b else lo
            self.regs.extend(range(lo, hi + 1))
        if not self.regs:
            raise RuntimeError(f"no readable range in {base}/range")
        fd = os.open(self.path, os.O_RDONLY)
        try:
            first = os.read(fd, 64).decode()
        finally:
            os.close(fd)
        # one line is "rr: vv\n"; we asked for 64 bytes, so several lines came back:
        # only registers that fit were read, and the first lines are below 0x22
        line = first.split("\n")[0] + "\n"
        self.linelen = len(line)
        if int(line.split(":")[0], 16) != self.regs[0]:
            raise RuntimeError(f"unexpected regmap layout: {first!r}")
        want = [r for r in self.regs if r not in FLAG_REGS]
        # contiguous runs of wanted registers, as (line index, count)
        self.runs = []
        for r in want:
            i = self.regs.index(r)
            if self.runs and self.runs[-1][0] + self.runs[-1][1] == i:
                self.runs[-1][1] += 1
            else:
                self.runs.append([i, 1])

    def read(self):
        vals = {}
        fd = os.open(self.path, os.O_RDONLY)
        try:
            for idx, n in self.runs:
                os.lseek(fd, idx * self.linelen, os.SEEK_SET)
                data = os.read(fd, n * self.linelen).decode()
                for ln in data.splitlines():
                    k, _, v = ln.partition(":")
                    reg = int(k, 16)
                    if reg in FLAG_REGS:      # cannot happen; refuse loudly if it did
                        raise RuntimeError(f"read flag register {reg:#x}")
                    vals[reg] = int(v, 16)
        finally:
            os.close(fd)
        return vals


def u16(v, r):
    return (v[r] << 8) | v[r + 1] if r in v and r + 1 in v else None


def s16(v, r):
    x = u16(v, r)
    return None if x is None else (x - 0x10000 if x & 0x8000 else x)


def decode_charger(v):
    d = {}
    vreg = u16(v, 0x01); ichg = u16(v, 0x03); iindpm = u16(v, 0x06)
    d["c_vreg_mV"] = vreg * 10 if vreg is not None else ""
    d["c_ichg_mA"] = (ichg & 0x1FF) * 10 if ichg is not None else ""
    d["c_vindpm_mV"] = v[0x05] * 100 if 0x05 in v else ""
    d["c_iindpm_mA"] = (iindpm & 0x1FF) * 10 if iindpm is not None else ""
    for name, r in (("ibus_mA", 0x31), ("ibat_mA", 0x33), ("tdie_raw", 0x41)):
        d[f"c_{name}"] = s16(v, r) if s16(v, r) is not None else ""
    if d["c_tdie_raw"] != "":
        d["c_tdie_C"] = d.pop("c_tdie_raw") * 0.5
    else:
        d["c_tdie_C"] = d.pop("c_tdie_raw")
    for name, r in (("vbus_mV", 0x35), ("vac1_mV", 0x37), ("vac2_mV", 0x39),
                    ("vbat_mV", 0x3B), ("vsys_mV", 0x3D)):
        x = u16(v, r)
        d[f"c_{name}"] = x if x is not None else ""
    ts = u16(v, 0x3F)
    d["c_ts_pct"] = round(ts * 0.0976563, 2) if ts is not None else ""
    if 0x1C in v:
        d["c_chg_stat"] = CHG_STAT[(v[0x1C] >> 5) & 7]
        d["c_vbus_stat"] = (v[0x1C] >> 1) & 0xF
    for r in range(0x1B, 0x22):
        d[f"c_r{r:02X}"] = f"{v[r]:02X}" if r in v else ""
    d["c_r0A"] = f"{v[0x0A]:02X}" if 0x0A in v else ""
    d["c_r0F"] = f"{v[0x0F]:02X}" if 0x0F in v else ""
    d["c_r2E"] = f"{v[0x2E]:02X}" if 0x2E in v else ""
    return d


# ---- gauge over I2C_RDWR ------------------------------------------------------

class I2cMsg(ctypes.Structure):
    _fields_ = [("addr", ctypes.c_uint16), ("flags", ctypes.c_uint16),
                ("len", ctypes.c_uint16), ("buf", ctypes.POINTER(ctypes.c_uint8))]


class I2cRdwr(ctypes.Structure):
    _fields_ = [("msgs", ctypes.POINTER(I2cMsg)), ("nmsgs", ctypes.c_uint32)]


I2C_RDWR, I2C_M_RD = 0x0707, 0x0001


class Gauge:
    STD = {  # command: (name, signed)
        0x06: ("g_temp_dK", False), 0x08: ("g_volt_mV", False), 0x0A: ("g_batstat", False),
        0x0C: ("g_curr_mA", True), 0x10: ("g_remcap_mAh", False), 0x12: ("g_fcc_mAh", False),
        0x14: ("g_avgcurr_mA", True), 0x2C: ("g_rsoc_pct", False), 0x2E: ("g_soh_pct", False),
        0x30: ("g_chgvolt_mV", False), 0x32: ("g_chgcurr_mA", False),
    }
    MAC = {0x0050: "g_safety_alert", 0x0051: "g_safety_status", 0x0053: "g_pf_status",
           0x0054: "g_op_status", 0x0055: "g_chg_status", 0x0056: "g_gauging_status"}

    def __init__(self, bus, addr):
        if not os.path.exists(f"/dev/i2c-{bus}"):
            subprocess.run(["modprobe", "i2c-dev"], check=False)
        self.fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)
        self.addr = addr

    def xfer(self, wbuf, rlen):
        msgs = []
        wb = (ctypes.c_uint8 * len(wbuf))(*wbuf)
        msgs.append(I2cMsg(self.addr, 0, len(wbuf), wb))
        rb = None
        if rlen:
            rb = (ctypes.c_uint8 * rlen)()
            msgs.append(I2cMsg(self.addr, I2C_M_RD, rlen, rb))
        arr = (I2cMsg * len(msgs))(*msgs)
        fcntl.ioctl(self.fd, I2C_RDWR, I2cRdwr(arr, len(msgs)))
        return bytes(rb) if rb is not None else b""

    def std(self, cmd, signed):
        b = self.xfer([cmd], 2)
        return struct.unpack("<h" if signed else "<H", b)[0]

    def mac(self, sub, n):
        self.xfer([0x3E, sub & 0xFF, sub >> 8], 0)
        time.sleep(0.01)
        b = self.xfer([0x3E], 2 + n)
        echo = b[0] | (b[1] << 8)
        if echo != sub:
            raise RuntimeError(f"MAC echo {echo:#06x} != {sub:#06x}")
        return b[2:]

    def read(self):
        d = {}
        for cmd, (name, signed) in self.STD.items():
            try:
                d[name] = self.std(cmd, signed)
            except OSError as e:
                d[name] = f"err{e.errno}"
        if isinstance(d.get("g_batstat"), int):
            d["g_batstat"] = f"{d['g_batstat']:04X}"
        for sub, name in self.MAC.items():
            try:
                d[name] = self.mac(sub, 4).hex().upper()
            except (OSError, RuntimeError) as e:
                d[name] = f"err:{e}"
        try:
            da = self.mac(0x0071, 4)
            d["g_cell1_mV"], d["g_cell2_mV"] = struct.unpack("<HH", da[:4])
        except (OSError, RuntimeError) as e:
            d["g_cell1_mV"] = d["g_cell2_mV"] = f"err:{e}"
        return d

    def info(self):
        out = {}
        for sub, name, n in ((0x0001, "device_type", 2), (0x0002, "fw_version", 11),
                             (0x0003, "hw_version", 2)):
            try:
                out[name] = self.mac(sub, n).hex().upper()
            except (OSError, RuntimeError) as e:
                out[name] = f"err:{e}"
        return out


# ---- sampling -----------------------------------------------------------------

GAUGE_PSY = None
SYSFS_G = ["capacity", "voltage_now", "current_now", "temp", "status", "health", "charge_now",
           "charge_full", "power_avg", "time_to_full_now", "time_to_empty_now", "cycle_count"]
SYSFS_C = ["status", "health", "online", "voltage_now", "current_now", "input_current_limit",
           "constant_charge_voltage_max", "constant_charge_current_max",
           "input_current_regulation_active", "input_voltage_regulation_active",
           "thermal_regulation_active", "charge_control_start_threshold",
           "charge_control_end_threshold"]


def bat_temp_c(r):
    """Battery temperature in C from a row, or None for an implausible reading (shared-bus garbage)."""
    try:
        t = float(r["bat_temp"]) / 10
    except (TypeError, ValueError, KeyError):
        return None
    return t if -40 <= t <= 100 else None


def soc_temp():
    vals = []
    for z in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        try:
            v = int(rd(z)) / 1000
            if -40 <= v <= 150:  # the gauge is a thermal zone too and shares its garbage
                vals.append(v)
        except ValueError:
            pass
    return max(vals) if vals else ""


def sample(t0, phase, cyc, regmap, gauge, do_gauge):
    r = {"time": now(), "t_s": round(time.time() - t0, 1), "cycle": cyc, "phase": phase}
    for k in SYSFS_G:
        r[f"bat_{k}"] = rd(f"{GAUGE_PSY}/{k}")
    for k in SYSFS_C:
        r[f"chg_{k}"] = rd(f"{CHG}/{k}")
    for p in sorted(glob.glob(f"{PSY}/tcpm-source-psy-*")):
        r["pd_voltage_now"] = rd(f"{p}/voltage_now")
        r["pd_current_max"] = rd(f"{p}/current_max")
    r["soc_temp_max_C"] = soc_temp()
    r["load1"] = os.getloadavg()[0]
    try:
        r.update(decode_charger(regmap.read()))
    except Exception as e:  # keep logging whatever else we have
        r["c_error"] = str(e)
    gkeys = [n for n, _ in Gauge.STD.values()] + list(Gauge.MAC.values()) + ["g_cell1_mV", "g_cell2_mV"]
    g = {}
    if gauge and do_gauge:
        try:
            g = gauge.read()
        except Exception as e:
            g = {"g_temp_dK": f"err:{e}"}
    for k in gkeys:
        r[k] = g.get(k, "")
    r.setdefault("c_error", "")
    return r


# ---- control ------------------------------------------------------------------

class Load:
    def __init__(self, cmd):
        self.cmd = cmd
        self.p = None

    def start(self):
        if self.cmd and self.p is None:
            self.p = subprocess.Popen(self.cmd, shell=True, start_new_session=True,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self):
        if self.p is not None:
            try:
                os.killpg(self.p.pid, signal.SIGTERM)
                self.p.wait(10)
            except Exception:
                try:
                    os.killpg(self.p.pid, signal.SIGKILL)
                except Exception:
                    pass
            self.p = None


def status(base):
    runs = sorted(glob.glob(f"{base}/*/"), key=os.path.getmtime)
    if not runs:
        print("no runs in", base); return
    d = runs[-1]
    print(d)
    print("".join(open(f"{d}/events.log").readlines()[-8:]), end="")
    try:
        rows = list(csv.DictReader(open(f"{d}/log.csv")))
    except OSError:
        return
    if rows:
        r = rows[-1]
        keys = ["time", "phase", "bat_capacity", "bat_voltage_now", "bat_current_now", "bat_temp",
                "c_chg_stat", "c_ibat_mA", "c_ibus_mA", "c_vbus_mV", "c_tdie_C", "chg_charge_control_end_threshold"]
        print(f"rows={len(rows)} last: " + "  ".join(f"{k}={r.get(k)}" for k in keys))


def last(base):
    """One JSON line: newest run's last CSV row plus its dir, for the test rig orchestrator."""
    runs = sorted(glob.glob(f"{base}/*/log.csv"), key=os.path.getmtime)
    if not runs:
        print("{}"); return
    p = runs[-1]
    with open(p, "rb") as f:
        header = f.readline().decode()
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - 16384))
        tail = f.read().decode(errors="replace").splitlines()
    row = next(csv.DictReader([header, tail[-1]])) if len(tail) > 1 else {}
    row["_dir"] = os.path.dirname(p)
    row["_age_s"] = round(time.time() - os.path.getmtime(p), 1)
    print(json.dumps(row))


DEFAULT_OUT = "/home/user/charge_cycle"


def arg_out():
    """--out value for the --status/--last shortcuts, without the full parser."""
    if "--out" in sys.argv[:-1]:
        return sys.argv[sys.argv.index("--out") + 1]
    return DEFAULT_OUT


def main():
    global GAUGE_PSY
    if "--status" in sys.argv:
        return status(arg_out())
    if "--last" in sys.argv:
        return last(arg_out())
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True, help="board label, e.g. mod-unit or control-unit")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--low", type=int, default=10, help="discharge floor, percent: load stops here")
    ap.add_argument("--interval", type=float, default=10)
    ap.add_argument("--gauge-interval", type=float, default=60, help="0 = no direct gauge I2C")
    ap.add_argument("--load-cmd", default="stress-ng --cpu 4 --cpu-load 60")
    ap.add_argument("--vmin", type=int, default=6400, help="stop the load below this pack mV")
    ap.add_argument("--tmax", type=float, default=45, help="pause the load above this battery C (gauge alert is 45)")
    a = ap.parse_args()

    if os.geteuid() != 0:
        sys.exit("run as root")
    gp = [p for p in glob.glob(f"{PSY}/bq28z*")]
    if not gp:
        sys.exit("no bq28z gauge in power_supply")
    GAUGE_PSY = gp[0]
    endp, startp = f"{CHG}/charge_control_end_threshold", f"{CHG}/charge_control_start_threshold"
    if not os.path.exists(endp):
        sys.exit(f"{endp} missing: this kernel lacks the charge thresholds (needs build 1615+)")

    run = time.strftime("%Y%m%d-%H%M%S")
    out = Out(os.path.join(a.out, f"{a.name}-{run}"))
    regmap = Regmap(REGMAP)
    gauge = None
    if a.gauge_interval > 0:
        try:
            gauge = Gauge(GAUGE_BUS, GAUGE_ADDR)
        except OSError as e:
            out.event(f"WARN no direct gauge access: {e}")

    orig = {"end": rd(endp), "start": rd(startp)}
    load = Load(a.load_cmd)

    def restore(*_):
        load.stop()
        for p, v in ((startp, orig["start"]), (endp, orig["end"])):
            try:
                if v:
                    wr(p, v)
            except OSError as e:
                out.event(f"WARN restore {p}: {e}")
        out.event(f"restored thresholds start={rd(startp)} end={rd(endp)}")

    def on_term(*_):
        global stop_requested
        stop_requested = True
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    meta = {
        "name": a.name, "args": vars(a), "start": now(),
        "uname": os.uname().release, "os_release": rd("/etc/os-release"),
        "thresholds_orig": orig,
        "charger_regs_00_21_28_48": {f"{k:02X}": f"{v:02X}" for k, v in sorted(regmap.read().items())},
        "regmap_range": rd(f"{REGMAP}/range"),
        "gauge_info": gauge.info() if gauge else None,
        "gauge_sysfs": {k: rd(f"{GAUGE_PSY}/{k}") for k in os.listdir(GAUGE_PSY)
                        if os.path.isfile(f"{GAUGE_PSY}/{k}") and k != "uevent"},
        "charger_sysfs": {k: rd(f"{CHG}/{k}") for k in os.listdir(CHG)
                          if os.path.isfile(f"{CHG}/{k}") and k != "uevent"},
    }
    out.json("meta.json", meta)
    out.event(f"start {a.name} out={out.dir} thresholds={orig}")

    t0 = time.time()
    last_g = [0.0]
    state = {"phase": "init", "cyc": 0}

    def tick():
        do_g = gauge is not None and time.time() - last_g[0] >= a.gauge_interval
        if do_g:
            last_g[0] = time.time()
        r = sample(t0, state["phase"], state["cyc"], regmap, gauge, do_g)
        out.row(r)
        return r

    def num(x, default=None):
        try:
            return float(x)
        except (TypeError, ValueError):
            return default

    def sleep_tick():
        end = time.time() + a.interval
        while time.time() < end and not stop_requested:
            time.sleep(0.5)

    def follow():
        phase_file = os.path.join(a.out, "phase")
        wr(endp, 100)
        out.event(f"follow mode: phase from {phase_file}, end threshold {rd(endp)}")
        prev, latched, cool_until = None, False, 0
        while not stop_requested:
            ph = rd(phase_file) or "idle"
            if ph != prev:
                out.event(f"phase {prev} -> {ph}")
                prev, latched, cool_until = ph, False, 0
            state["phase"] = ph
            r = tick()
            if ph.startswith("discharge") and not latched:
                cap = num(r["bat_capacity"], 100)
                mv = num(r["bat_voltage_now"], 9e6) / 1000
                tc = bat_temp_c(r)
                if cap <= a.low or mv < a.vmin:
                    load.stop(); latched = True
                    out.event(f"discharge floor reached: {cap:.0f}% {mv:.0f} mV, load off until next phase")
                elif tc is not None and tc > a.tmax:
                    if load.p:
                        load.stop(); cool_until = time.time() + 300
                        out.event(f"battery {tc:.1f} C > {a.tmax}, load off for 5 min")
                elif time.time() >= cool_until and load.p is None and (tc is None or tc <= a.tmax - 2):
                    load.start()
                    out.event(f"load on at {cap:.0f}% {mv:.0f} mV")
            elif not ph.startswith("discharge") and load.p is not None:
                load.stop()
                out.event(f"load off ({ph})")
            sleep_tick()

    try:
        follow()
        out.event("stop requested")
    except Exception as e:
        out.event(f"ERROR {type(e).__name__}: {e}")
        raise
    finally:
        restore()
        os.sync()


if __name__ == "__main__":
    main()
