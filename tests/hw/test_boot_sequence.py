"""Console parser regressions; these tests do not access hardware."""

import re

import pytest
from pexpect import TIMEOUT

import test_reboot


class BufferedConsole:
    def __init__(self, output):
        self.output = output
        self.writes = []

    def expect(self, patterns, timeout):
        matches = [(m.start(), i, m) for i, pattern in enumerate(patterns)
                   if (m := re.search(pattern, self.output))]
        if not matches:
            raise TIMEOUT("no matching boot output")
        _, index, match = min(matches, key=lambda item: item[:2])
        before = self.output[:match.start()]
        self.output = self.output[match.end():]
        return index, before, match, self.output

    def write(self, data):
        self.writes.append(data)


@pytest.mark.parametrize("output,writes", [
    (b"Booting Desktop\r\nLinux version 7.3\r\nflipperone login: ", []),
    (b"\x1b[?2004huser@flipperone-03a42a-1178:~$ ", []),
    (b"U-Boot 2026.07\r\nStarting kernel\r\nflipperone login: ", [b"\r"]),
])
def test_boot_paths_accept_linux_once(monkeypatch, output, writes):
    monkeypatch.setattr(test_reboot.time, "sleep", lambda _: None)
    cpu = BufferedConsole(output)
    test_reboot.wait_for_linux(cpu)
    assert cpu.writes == writes


def test_kernel_banner_alone_does_not_mean_linux_is_ready():
    cpu = BufferedConsole(b"Linux version 7.3\r\nKernel panic - not syncing\r\n")
    with pytest.raises(TIMEOUT):
        test_reboot.wait_for_linux(cpu)


def test_repeating_bootloader_is_not_success(monkeypatch):
    monkeypatch.setattr(test_reboot.time, "sleep", lambda _: None)
    cpu = BufferedConsole(b"U-Boot 2026.07\r\n" * 4)
    with pytest.raises(pytest.fail.Exception, match="boot loop"):
        test_reboot.wait_for_linux(cpu)
