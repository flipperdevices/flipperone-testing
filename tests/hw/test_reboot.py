"""Reboots through the Debug Probe, watched from the job.

What re-enumerates on the DUT connector when the CPU or the MCU is reset, and
whether the job still owns its nodes afterwards: udev re-applies the place's
groups on every enumeration, and fo-lab reports the events into the job log.

Opt-in with `pytest --reboot`: a CPU reset takes the DUT through a full Linux boot
(with or without a full U-Boot banner), so these run in a job of their own
(FO_USB: dut, FO_UARTS with cpu-console and probe-cli).
"""

import json
import os
import threading
import time

import pytest
from pexpect import TIMEOUT

from conftest import read_for

pytestmark = pytest.mark.reboot

PROBE_PROMPT = rb"debug_probe>: "
MCU_PROMPT = rb"control>: "
NAMES = {"37c1:f101": "MCU USB (CPU off)", "37c1:f12f": "Linux gadget",
         "2207:350e": "RK3576 maskrom", "2207:350a": "rockusb"}


def usb_at(port):
    """vid:pid of the USB device on a kernel port, read from sysfs, or None."""
    try:
        with open(f"/sys/bus/usb/devices/{port}/idVendor") as v, open(f"/sys/bus/usb/devices/{port}/idProduct") as p:
            return f"{v.read().strip()}:{p.read().strip()}"
    except OSError:
        return None


def describe(ports):
    found = [f"{NAMES.get(ident, ident)} {ident} on {port}" for port in ports if (ident := usb_at(port))]
    return ", ".join(found) or "empty"


class Watcher(threading.Thread):
    """Polls the DUT connector and records every change with a timestamp."""

    def __init__(self, ports):
        super().__init__(daemon=True)
        self.ports = ports
        self.t0 = time.monotonic()
        self.timeline = [(0.0, describe(ports))]
        self._stop = threading.Event()

    def run(self):
        while not self._stop.wait(0.25):
            now = describe(self.ports)
            if now != self.timeline[-1][1]:
                self.timeline.append((round(time.monotonic() - self.t0, 1), now))

    def wait_for(self, predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate(describe(self.ports)):
                return True
            time.sleep(0.25)
        return False

    def stop(self):
        self._stop.set()
        self.join()
        return "\n".join(f"  +{t:6.1f}s  {state}" for t, state in self.timeline)


def opens(path):
    """True when the node opens for this job, else the error (Permission denied = the group is gone)."""
    try:
        os.close(os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK))
        return True
    except OSError as e:
        return f"{path}: {e.strerror}"


def pulse(probe, pin):
    for level in ("0", "1"):
        probe.write(f"gpio {pin} {level}\r".encode())
        probe.expect(PROBE_PROMPT, timeout=3)
        time.sleep(0.1)


def prompt(probe):
    read_for(probe, 0.5)   # open banner
    probe.write(b"\r")
    probe.expect(PROBE_PROMPT, timeout=3)


@pytest.fixture(scope="session")
def lease():
    with open(os.environ.get("FO_LEASE", "/run/fo/lease.json")) as f:
        return json.load(f)["duts"][0]


@pytest.fixture
def dut_ports(lease):
    usb = lease.get("usb") or {}
    if "dut" not in usb:
        pytest.skip("the DUT connector (FO_USB: dut) is not part of this lease")
    return usb["dut"]["ports"]


LINUX_READY = rb"login: |[\w.-]+@[\w.-]+:[^\r\n]*[#$] "
UBOOT_BANNER = rb"U-Boot 20\d\d"


def wait_for_linux(cpu, timeout=240):
    """Accept direct Linux/Falcon boot and the older interactive U-Boot path."""
    deadline = time.monotonic() + timeout
    for _ in range(4):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TIMEOUT("Linux console did not become ready after CPU reset")
        index, before, match, _ = cpu.expect(
            [LINUX_READY, UBOOT_BANNER], timeout=remaining)
        print((before + match.group(0)).decode(errors="replace"))
        if index == 0:
            return  # The login marker was consumed here; do not wait for it twice.
        time.sleep(2)  # Older U-Boot menu: select its default entry.
        cpu.write(b"\r")
    pytest.fail("repeated U-Boot banners without a Linux console (boot loop)")


def test_cpu_reset_reboots_linux_and_reenumerates_the_gadget(console, lease, dut_ports):
    probe, cpu = console("probe-cli"), console("cpu-console")
    prompt(probe)
    if not any(usb_at(port) == "37c1:f12f" for port in dut_ports):
        pytest.skip(f"no Linux gadget on the DUT connector before the test: {describe(dut_ports)}")
    read_for(cpu, 0.5)
    watch = Watcher(dut_ports)
    watch.start()
    pulse(probe, "cpu_reset")
    gone = watch.wait_for(lambda state: "Linux gadget" not in state, 20)
    try:
        assert gone, "the Linux gadget did not leave the DUT connector after cpu_reset"
        wait_for_linux(cpu)
        back = watch.wait_for(lambda state: "Linux gadget" in state, 60)
    finally:
        print("DUT connector during the CPU reset:\n" + watch.stop())
    assert back, "Linux is up but its gadget did not come back on the DUT connector"
    # the fresh nodes belong to the lease again: udev applied the place's group
    node = lease["usb"]["dut"]["path"]
    assert opens(node) is True, opens(node)
    print(f"{node} -> {os.path.realpath(node)} opens after the re-enumeration")


def test_mcu_reset_keeps_the_job_in_control(console, lease, dut_ports):
    probe = console("probe-cli")
    prompt(probe)
    watch = Watcher(dut_ports)
    watch.start()
    pulse(probe, "mcu_reset")
    time.sleep(15)   # whatever the MCU does to the mux and to the CPU shows up on the connector
    print("DUT connector after the MCU reset:\n" + watch.stop())

    probe.write(b"settings info\r")
    probe.expect(PROBE_PROMPT, timeout=3)
    usb = lease.get("usb") or {}
    for role in ("probe", "dut"):
        if role in usb and os.path.exists(usb[role]["path"]):
            assert opens(usb[role]["path"]) is True, opens(usb[role]["path"])
            print(f"{usb[role]['path']} -> {os.path.realpath(usb[role]['path'])} opens")
    if "mcu-cli" in lease["uarts"]:
        # like fo-lab's own mcu-cli step: Ctrl-C, let the prompt settle, then ask
        mcu = console("mcu-cli")
        mcu.write(b"\x03")
        read_for(mcu, 0.5)
        mcu.write(b"device_info\r")
        try:
            _, before, match, _ = mcu.expect(rb"rp2350_firmware_version\s*:\s*\S+", timeout=5)
            reply = before + match.group(0) + read_for(mcu, 1.0)
            print("MCU after the reset: " + reply.decode(errors="replace").replace("\r", "").strip()[-400:])
        except TIMEOUT:
            print("MCU CLI: no device_info reply within 5s (known-flaky UART)")
