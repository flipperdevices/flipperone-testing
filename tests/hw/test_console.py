from conftest import read_for


def test_probe_cli_answers(console):
    probe = console("probe-cli")
    read_for(probe, 0.5)  # open banner
    probe.write(b"\r")
    probe.expect(rb"debug_probe>: ", timeout=3)
    probe.write(b"settings info\r")
    _, before, _, _ = probe.expect(rb"debug_probe>: ", timeout=3)
    text = before.decode(errors="replace")
    print(text)
    assert text.replace("settings info", "").strip(), "settings info printed nothing"


def test_cpu_console_opens(console):
    cpu = console("cpu-console")
    seen = read_for(cpu, 2.0)
    cpu.write(b"\r")
    seen += read_for(cpu, 3.0)
    text = seen.decode(errors="replace")
    print(repr(text))
    if "=> " in text:
        state = "U-Boot prompt"
    elif "login:" in text or text.rstrip().endswith(("$", "#")):
        state = "Linux"
    elif text.strip():
        state = "output, no prompt"
    else:
        state = "silent (CPU off?)"
    print(f"CPU console: {state}")
