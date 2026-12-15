"""Leased UART recovery frames results without SSH, resets or credential reporting."""
from contextlib import nullcontext
import json
import os
import re
import shlex
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fone_testing.infrastructure.lab.client import Lab
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT


def bench(auto=False, prompt='user@flipper:~$ ', *, lose_byte=False):
    calls = []
    received = []
    corrupted = False
    reporter = SimpleNamespace(step=lambda _: nullcontext(), register_secret=Mock(), attach_json=Mock())
    context = SimpleNamespace(secrets=[], reporting=reporter)
    network = {'username': 'user', 'password': '-private-console-password', 'address': '192.0.2.1'}
    def run(argv, label, **kwargs):
        nonlocal corrupted
        assert argv[:2] == ['fo', 'uart'] and argv[-2] == '--'
        assert 'cpu-console' in argv
        assert network['password'] in context.secrets
        line = argv[-1];calls.append(line)
        if line == '\x03':
            text = 'flipper login: user (automatic login)\n' + prompt if auto else 'flipper login: '
        elif line == '':text = prompt if auto else 'flipper login: '
        elif line == network['username']:text = 'Password: '
        elif line == network['password']:text = prompt
        elif line == 'exit':text = 'flipper login: '
        else:
            assert line.startswith(' HISTFILE=/dev/null; ')
            assert len(line.encode()) < 512
            part = re.search(r'_fone_probe=(?:"\$_fone_probe")?([A-Za-z0-9+/=]+)', line)
            if lose_byte and part and not corrupted:
                line = line[:part.start(1)] + line[part.start(1) + 1:]
                corrupted = True
            received.append(line)
            # Use a real shell for quoting/expansion. Only sudo and the Python
            # path are substituted; the recovery source is harmless test code.
            script = ('sudo() { shift; "$@"; }\npython3() { ' + shlex.quote(sys.executable)
                      + ' "$@"; }\n' + '\n'.join(received))
            result = subprocess.run(['/bin/sh', '-c', script], capture_output=True, text=True, timeout=5)
            assert result.returncode == 0, result.stderr
            text = 'echoed command: ' + line + '\n' + result.stdout + prompt
        # Echoed printf literals must not satisfy a transfer acknowledgement.
        matched = re.search(argv[argv.index('--expect') + 1], text, re.S)
        assert matched is not None, text
        return SimpleNamespace(returncode=0, stdout=text[:matched.end()].encode())
    context.commands = SimpleNamespace(run=run)
    return Lab(context), context, network, calls


@pytest.mark.parametrize('auto', [False, True])
@pytest.mark.parametrize('prompt', ['user@flipper:~$ ', '-bash-5.2$ '])
def test_console_probe_authenticates_and_frames_a_complete_reply_without_reset(auto, prompt):
    lab, context, network, calls = bench(auto, prompt)
    assert lab.console_probe('def probe(request): return {"boot":"new","units":[{"stopped":True}]}', network) == {
        'boot': 'new', 'units': [{'stopped': True}]}
    assert calls[-1] == 'exit'
    assert (network['password'] in calls) is not auto
    context.reporting.register_secret.assert_called_with(network['password'])


def test_console_probe_preserves_failure_and_logs_out():
    lab, _, network, calls = bench()
    with pytest.raises(Failure, match='CPU console recovery failed: fixture failure'):
        lab.console_probe('raise RuntimeError("fixture failure")', network)
    assert calls[-1] == 'exit'


def test_console_probe_rejects_an_overlong_payload_before_sending_anything():
    lab, _, network, calls = bench()
    with pytest.raises(Failure, match='payload size'):
        lab.console_probe('def probe(request): return ' + repr(os.urandom(6000).hex()), network)
    assert calls == []


def test_shipping_shutdown_probe_fits_the_payload_bound():
    source = (LINUX_REMOTE_ROOT / 'user_update_control.py').read_text()
    request = {'owned': [['fone-user-boot-' + 'a' * 32 + '-' + 'b' * 32 + '.service',
                          '00000000-0000-0000-0000-000000000001']]}
    context = SimpleNamespace(secrets=[], reporting=None, commands=SimpleNamespace(
        run=Mock(side_effect=Failure('fixture UART intercept'))))
    with pytest.raises(Failure, match='fixture UART intercept'):
        Lab(context).console_probe(source, {'username': 'user', 'password': 'private'}, request=request)
    context.commands.run.assert_called_once()


def test_console_probe_sends_a_large_payload_in_acknowledged_short_lines():
    lab, _, network, calls = bench()
    value = os.urandom(1024).hex()
    assert lab.console_probe('def probe(request): return ' + repr(value), network) == value
    transfers = [line for line in calls if '_fone_probe=' in line]
    assert len(transfers) > 10
    assert max(len(line.encode()) for line in calls) < 512
    assert calls[-1] == 'exit'


def test_console_probe_refuses_to_execute_a_payload_with_a_lost_uart_byte():
    lab, _, network, calls = bench(lose_byte=True)
    with pytest.raises(Failure, match='payload checksum mismatch; probe was not executed'):
        lab.console_probe('def probe(request): return ' + repr(os.urandom(1024).hex()), network)
    assert not any('zlib.decompress' in line for line in calls)
    assert calls[-1] == 'exit'


def test_console_probe_bounds_transfer_time_and_logs_out(monkeypatch):
    import fone_testing.infrastructure.lab.client as client
    lab, context, network, calls = bench()
    clock = [0]
    monkeypatch.setattr(client.time, 'monotonic', lambda: clock[0])
    original = context.commands.run
    def slow_transfer(argv, *args, **kwargs):
        reply = original(argv, *args, **kwargs)
        if '_fone_probe=' in argv[-1]:
            clock[0] = 16
        return reply
    context.commands.run = slow_transfer
    with pytest.raises(Failure, match='payload transfer timed out'):
        lab.console_probe('def probe(request): return ' + repr(os.urandom(1024).hex()), network)
    assert not any('zlib.decompress' in line for line in calls)
    assert calls[-1] == 'exit'


@pytest.mark.parametrize('changed_mac', [False, True])
def test_nonreset_network_discovery_uses_recorded_interface_even_after_dhcp(changed_mac):
    context=SimpleNamespace(reporting=None)
    lab=Lab(context)
    lab.console_probe=Mock(return_value=[
        {'ifname':'wifi','address':'other','addr_info':[{'family':'inet','scope':'global','local':'192.168.1.2'}]},
        {'ifname':'eth0','address':'new-mac' if changed_mac else 'original-mac',
         'addr_info':[{'family':'inet','scope':'global','local':'192.0.2.2'}]}])
    network={'address':'192.0.2.1','username':'user','password':'private'}
    observed=lab.discover_network(network,{'ifname':'eth0','address':'original-mac'})
    assert observed=={**network,'address':'192.0.2.2'}
    assert 'ip' in lab.console_probe.call_args.args[0]
    assert "'-4'" not in lab.console_probe.call_args.args[0]


def test_network_discovery_follows_the_mac_after_kernel_interface_rename():
    lab=Lab(SimpleNamespace(reporting=None))
    lab.console_probe=Mock(return_value=[
        {'ifname':'eth0','address':'same-mac','addr_info':[
            {'family':'inet6','scope':'global','local':'2001:db8::1'},
            {'family':'inet','scope':'global','local':'192.0.2.2'}]}])
    assert lab.discover_network({'address':'192.0.2.1','username':'user'},
        {'ifname':'end0','address':'same-mac'})['address']=='192.0.2.2'


def test_network_discovery_distinguishes_a_bridge_sharing_its_port_mac():
    lab=Lab(SimpleNamespace(reporting=None))
    lab.console_probe=Mock(return_value=[
        {'ifname':'eth0','address':'shared','addr_info':[]},
        {'ifname':'br0','address':'shared','addr_info':[{'family':'inet','scope':'global','local':'192.0.2.2'}]}])
    assert lab.discover_network({'address':'192.0.2.1','username':'user'},
        {'ifname':'br0','address':'shared'})['address']=='192.0.2.2'


@pytest.mark.parametrize('arrives', [True, False])
def test_discovery_waits_for_dhcp_on_the_dut_and_stops_at_its_deadline(monkeypatch, arrives):
    import subprocess
    import time
    lab=Lab(SimpleNamespace(reporting=None))
    waiting=[{'ifname':'end0','address':'mac','addr_info':[]}]
    ready=[{'ifname':'end0','address':'mac','addr_info':[
        {'family':'inet','scope':'global','local':'192.0.2.2'}]}]
    replies=iter([waiting, ready if arrives else waiting])
    queries=[]
    def output(argv, **kwargs):
        assert argv==['ip','-j','address','show'] and kwargs['timeout']==5
        queries.append(argv)
        return json.dumps(next(replies)).encode()
    monkeypatch.setattr(subprocess,'check_output',output)
    clock=iter([0, 0, 1 if arrives else 61])
    monkeypatch.setattr(time,'monotonic',lambda:next(clock))
    sleeper=Mock();monkeypatch.setattr(time,'sleep',sleeper)
    def console(source, network, **kwargs):
        assert kwargs['timeout']==80
        namespace={};exec(source,namespace)
        return namespace['probe'](kwargs['request'])
    lab.console_probe=console
    if arrives:
        assert lab.discover_network({'address':'192.0.2.1'},
            {'ifname':'end0','address':'mac'})['address']=='192.0.2.2'
    else:
        with pytest.raises(Failure,match='no usable IPv4'):
            lab.discover_network({'address':'192.0.2.1'},{'ifname':'end0','address':'mac'})
    assert len(queries)==2
    sleeper.assert_called_once_with(1)
