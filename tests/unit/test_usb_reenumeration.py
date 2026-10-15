"""Exercise the reset proof with fake subprocesses only."""
from contextlib import nullcontext
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location('usb_reset_contract', Path(__file__).parents[1] / 'hw/test_usb_reenumeration.py')
usb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(usb)


def test_usb_reset_sequence_is_bounded_and_does_not_capture_console(tmp_path, monkeypatch):
    lease = tmp_path / 'lease.json'
    lease.write_text(json.dumps({'lease': 'synthetic', 'duts': [{'name': 'dut0',
        'uarts': {'probe-cli': {'path': '/fake/uart'}}, 'usb': {'probe': {'path': '/fake/usb'}}}]}))
    monkeypatch.setenv('FO_LEASE', str(lease))
    calls = []
    def fake_run(argv, **options):
        calls.append((argv, options))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(usb.subprocess, 'run', fake_run)
    usb.test_probe_usb_reset_preserves_lease(SimpleNamespace(step=lambda _: nullcontext()))
    assert [argv[1] for argv, _ in calls] == ['uart', 'usbreset', 'wait', 'wait', 'uart']
    assert [options['timeout'] for _, options in calls] == [10, 10, 25, 10, 10]
    assert all(options['stdout'] == options['stderr'] == usb.subprocess.DEVNULL for _, options in calls)


def test_failed_reset_stops_before_reopening(monkeypatch):
    calls = []
    monkeypatch.setattr(usb, 'lease_identity', lambda: 'synthetic')
    def fake_run(argv, **options):
        calls.append(argv[1])
        return SimpleNamespace(returncode=7 if argv[1] == 'usbreset' else 0)
    monkeypatch.setattr(usb.subprocess, 'run', fake_run)
    with pytest.raises(AssertionError, match='exit 7'):
        usb.test_probe_usb_reset_preserves_lease(SimpleNamespace(step=lambda _: nullcontext()))
    assert calls == ['uart', 'usbreset']
