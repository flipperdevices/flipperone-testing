"""Leased UART recovery frames results without SSH, resets or credential reporting."""
from contextlib import nullcontext, redirect_stdout
import base64
import io
import json
import os
import re
import shlex
from types import SimpleNamespace
from unittest.mock import Mock
import zlib

import pytest

from fone_testing.infrastructure.lab.client import Lab
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT


def bench(auto=False, prompt='user@flipper:~$ '):
    calls = []
    reporter = SimpleNamespace(step=lambda _: nullcontext(), register_secret=Mock(), attach_json=Mock())
    context = SimpleNamespace(secrets=[], reporting=reporter)
    network = {'username': 'user', 'password': '-private-console-password', 'address': '192.0.2.1'}
    def run(argv, label, **kwargs):
        assert argv[:2] == ['fo', 'uart'] and argv[-2] == '--'
        assert 'cpu-console' in argv
        assert network['password'] in context.secrets
        line = argv[-1];calls.append(line)
        if line == '\x03':
            text = 'flipper login: user (automatic login)\n' + prompt if auto else 'flipper login: '
        elif line == '':text = 'flipper login: '
        elif line == network['username']:text = 'Password: '
        elif line == network['password']:text = prompt
        elif line == 'exit':text = 'flipper login: '
        else:
            assert line.startswith(' HISTFILE=/dev/null; ')
            assert len(line.encode()) <= 3000
            decoder = shlex.split(line)[-1]
            encoded = re.search(r"b64decode\('([^']+)'\)", decoder)[1]
            program = zlib.decompress(base64.b64decode(encoded)).decode()
            output = io.StringIO()
            with redirect_stdout(output):exec(program, {})
            text = 'echoed command: ' + line + '\n' + output.getvalue() + prompt
        return SimpleNamespace(returncode=0, stdout=text.encode())
    context.commands = SimpleNamespace(run=run)
    return Lab(context), context, network, calls


@pytest.mark.parametrize('auto', [False, True])
@pytest.mark.parametrize('prompt', ['user@flipper:~$ ', '-bash-5.2$ '])
def test_console_probe_authenticates_and_frames_a_complete_reply_without_reset(auto, prompt):
    lab, context, network, calls = bench(auto, prompt)
    assert lab.console_probe('value={"boot":"new","units":[{"stopped":True}]}', network) == {
        'boot': 'new', 'units': [{'stopped': True}]}
    assert calls[-1] == 'exit'
    assert (network['password'] in calls) is not auto
    context.reporting.register_secret.assert_called_with(network['password'])


def test_console_probe_preserves_failure_and_logs_out():
    lab, _, network, calls = bench()
    with pytest.raises(Failure, match='CPU console recovery failed: fixture failure'):
        lab.console_probe('raise RuntimeError("fixture failure")', network)
    assert calls[-1] == 'exit'


def test_console_probe_rejects_an_overlong_tty_line_before_sending_anything():
    lab, _, network, calls = bench()
    with pytest.raises(Failure, match='TTY line size'):
        lab.console_probe('value=' + repr(os.urandom(6000).hex()), network)
    assert calls == []


def test_shipping_shutdown_probe_fits_the_tty_bound():
    source = (AGENTS_ROOT / 'user_update_control.py').read_text().split('\nif __name__ ==', 1)[0]
    source += '\nvalue=[stop("fone-user-boot-' + 'a' * 32 + '-' + 'b' * 32 + '.service",' \
              '"00000000-0000-0000-0000-000000000001")]\n'
    context = SimpleNamespace(secrets=[], reporting=None, commands=SimpleNamespace(
        run=Mock(side_effect=Failure('fixture UART intercept'))))
    with pytest.raises(Failure, match='fixture UART intercept'):
        Lab(context).console_probe(source, {'username': 'user', 'password': 'private'})
    context.commands.run.assert_called_once()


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
        return namespace['value']
    lab.console_probe=console
    if arrives:
        assert lab.discover_network({'address':'192.0.2.1'},
            {'ifname':'end0','address':'mac'})['address']=='192.0.2.2'
    else:
        with pytest.raises(Failure,match='no usable IPv4'):
            lab.discover_network({'address':'192.0.2.1'},{'ifname':'end0','address':'mac'})
    assert len(queries)==2
    sleeper.assert_called_once_with(1)
