import re

import pytest

from conftest import read_for

KNOWN_ISSUE = "MCU UART: log lines enter the CLI as commands, commands get no reply"


@pytest.mark.xfail(strict=False, reason=KNOWN_ISSUE)
def test_mcu_cli_help(console):
    mcu = console("mcu-cli")
    mcu.write(b"\x03\r")
    read_for(mcu, 1.0)
    mcu.write(b"help\r")
    _, before, _, _ = mcu.expect(rb"control>: ", timeout=3)
    text = before.decode(errors="replace")
    print(text)
    assert "Available commands" in text


@pytest.mark.xfail(strict=False, reason=KNOWN_ISSUE)
def test_mcu_log_has_log_lines(console):
    log = console("mcu-log")
    text = read_for(log, 3.0).decode(errors="replace")
    print(repr(text))
    assert re.search(r"\[[VDIWE]\]", text), "no log line within 3s"
