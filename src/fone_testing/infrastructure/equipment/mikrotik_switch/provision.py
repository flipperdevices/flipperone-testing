"""Render a one-time restricted switch broker; execution is an operator operation."""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import secrets

from fone_testing.infrastructure.equipment.mikrotik.client import ros_string
from fone_testing.infrastructure.equipment.mikrotik.provision import ssh_command

TAG = 'fo-system-testing/vlan-infrastructure'


def render(public_key, sources, *, bridge, trunk, access_ports, additional_trunks=(), first=2100, last=2199):
    if not re.fullmatch(r'(ssh-ed25519|ssh-rsa) [A-Za-z0-9+/=]+(?: [^\r\n]+)?\s*', public_key):
        raise ValueError('Expected one OpenSSH public key')
    if not re.fullmatch('[A-Za-z0-9_-]{1,32}', bridge):
        raise ValueError('Invalid bridge name')
    ports = [trunk, *additional_trunks, *access_ports]
    if (not access_ports or len(set(ports)) != len(ports)
            or any(not re.fullmatch('ether[1-9][0-9]*', p) for p in ports)):
        raise ValueError('Trunk and access ports must be distinct physical Ethernet ports')
    if (type(first) is not int or type(last) is not int or not 2 <= first <= last <= 4094
            or any(first <= p <= last for p in (200, 201, 300, 400))):
        raise ValueError('Test range must exclude protected management/office VLANs')
    sources = [str(ipaddress.ip_network(s, strict=True)) for s in sources]
    if not sources or any(ipaddress.ip_network(s).version != 4 or ipaddress.ip_network(s).prefixlen != 32 for s in sources):
        raise ValueError('CI sources must be explicit IPv4 /32 addresses')
    config = {'__BRIDGE__': ros_string(bridge), '__TRUNK__': ros_string(trunk),
              '__ACCESS__': ros_string(json.dumps(list(access_ports))),
              '__TRUNKS__': ros_string(json.dumps([trunk, *additional_trunks])), '__FIRST__': str(first), '__LAST__': str(last)}
    folder = Path(__file__).with_name('routeros')
    common = (folder/'common.rsc').read_text()
    for key, value in config.items():
        common = common.replace(key, value)
    control = common + '\n' + (folder/'control.rsc').read_text()
    watchdog = common + '\n' + (folder/'watchdog.rsc').read_text()
    lines = [
        '# Installs only the owned broker/account/watchdog. Physical port changes occur inside a bounded test lease.',
        ':local control ' + ros_string(control), ':local watchdog ' + ros_string(watchdog),
        ':local parsedControl [:parse $control]', ':local parsedWatchdog [:parse $watchdog]',
        ':if ([:len [/system script find where name="fo-vlan-control"]]>0 || [:len [/system script find where name="fo-vlan-gc"]]>0 || [:len [/tool netwatch find where name="fo-vlan-watchdog"]]>0 || [:len [/user find where name="fo-vlan-ci"]]>0 || [:len [/user group find where name="fo-vlan-ci"]]>0) do={:error "VLAN infrastructure already exists; refusing overwrite"}',
        ':if ([:len [/interface bridge find where name=' + ros_string(bridge) + ']]!=1 || ![/interface bridge get ' + ros_string(bridge) + ' vlan-filtering]) do={:error "expected an existing VLAN-aware bridge"}',
        ':local trunk [/interface bridge port find where interface=' + ros_string(trunk) + ']',
        ':if ([:len $trunk]!=1 || [/interface bridge port get $trunk bridge]!=' + ros_string(bridge) + ') do={:error "expected uplink on the configured bridge"}',
    ]
    for port in additional_trunks:
        lines.append(':local peer [/interface bridge port find where interface=' + ros_string(port) + ']')
        lines.append(':if ([:len $peer]!=1 || [/interface bridge port get $peer bridge]!=' + ros_string(bridge) + ' || [/interface bridge port get $peer frame-types]!="admit-all" || [/interface bridge port get $peer disabled]) do={:error "additional trunk is not ready; no global reconfiguration performed"}')
    for port in access_ports:
        lines.append(':if ([:len [/interface ethernet find where name=' + ros_string(port) + ']]!=1 || [:len [/interface bridge port find where interface=' + ros_string(port) + ']]>0 || [:len [/ip address find where interface=' + ros_string(port) + ']]>0 || [:len [/ip dhcp-client find where interface=' + ros_string(port) + ']]>0) do={:error "test access port is already in use"}')
    lines += [
        '/system script add name=fo-vlan-control policy=read,write,test dont-require-permissions=yes comment=' + ros_string(TAG) + ' source=$control',
        '/system script add name=fo-vlan-gc policy=read,write,test dont-require-permissions=no comment=' + ros_string(TAG) + ' source=$watchdog',
        '/tool netwatch add name=fo-vlan-watchdog host=127.0.0.1 type=simple interval=15s timeout=1s start-delay=1s startup-delay=15s test-script="/system script run fo-vlan-gc use-script-permissions" comment=' + ros_string('{"token":""}'),
        '/user group add name=fo-vlan-ci policy=ssh,read',
        '/user add name=fo-vlan-ci group=fo-vlan-ci disabled=yes address=' + ','.join(sources) + ' password=' + ros_string(secrets.token_urlsafe(32)) + ' comment=' + ros_string(TAG),
        '/file add name=fo-vlan-ci.pub type=file contents=' + ros_string(public_key.strip()+'\n'),
        '/user ssh-keys import user=fo-vlan-ci public-key-file=fo-vlan-ci.pub',
        '/file remove [find where name="fo-vlan-ci.pub"]',
        '/user enable [find where name="fo-vlan-ci"]', ':put "FO_VLAN_PROVISIONED"',
    ]
    source = '{\n' + '\n'.join(lines) + '\n}\n'
    # Validate command size before writing or attempting installation.
    ssh_command(source)
    return source


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--public-key', type=Path, required=True)
    p.add_argument('--source', action='append', required=True)
    p.add_argument('--bridge', required=True)
    p.add_argument('--trunk', required=True)
    p.add_argument('--access-port', action='append', required=True)
    p.add_argument('--additional-trunk', action='append', default=[])
    p.add_argument('--first-vlan', type=int, default=2100)
    p.add_argument('--last-vlan', type=int, default=2199)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args(argv)
    value = render(a.public_key.read_text(), a.source, bridge=a.bridge, trunk=a.trunk,
                   access_ports=a.access_port, additional_trunks=a.additional_trunk, first=a.first_vlan, last=a.last_vlan)
    with a.output.open('x') as stream:
        a.output.chmod(0o600)
        stream.write(value)
    print('Rendered switch broker: ' + str(a.output))


if __name__ == '__main__':
    main()
