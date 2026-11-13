"""Render the exact one-time RouterOS setup for administrator review.

python3 -m fone_testing.infrastructure.equipment.mikrotik.provision --public-key ci.pub \
    --source 10.46.30.241/32 --output /private/tmp/fone-wifi-setup.rsc

This command only writes a local file. It does not connect to the router.
"""
from __future__ import annotations

import argparse
import ipaddress
from pathlib import Path
import re
import secrets

from .client import ros_string


TAG = 'fo-system-testing/wifi-infrastructure'


def script_sources():
    directory = Path(__file__).with_name('routeros')
    return ((directory / 'control.rsc').read_text(), (directory / 'watchdog.rsc').read_text())


def _script_literal(source):
    """Escape script syntax and line breaks without tripling the SSH line size."""
    return '"' + ''.join(chr(byte) if 32 <= byte < 127 and byte not in b'"\\$'
                         else f'\\{byte:02X}' for byte in source.encode('utf-8')) + '"'


def render(public_key, sources):
    if not re.fullmatch(r'(ssh-ed25519|ssh-rsa) [A-Za-z0-9+/=]+(?: [^\r\n]+)?\s*', public_key):
        raise ValueError('Expected one OpenSSH public key')
    sources = [str(ipaddress.ip_network(source, strict=True)) for source in sources]
    if not sources or any(ipaddress.ip_network(source).prefixlen != 32 for source in sources):
        raise ValueError('CI access must be restricted to explicit IPv4 /32 sources')
    control, watchdog = script_sources()
    lines = [
        '# One-time isolated Wi-Fi test infrastructure.',
        '# No reset/reboot, physical radio, uplink, VLAN or existing route changes.',
        '# Re-run is refused; upgrades must be reviewed separately.',
        ':local control ' + _script_literal(control),
        ':local watchdog ' + _script_literal(watchdog),
        ':local parsedControl [:parse $control]',
        ':local parsedWatchdog [:parse $watchdog]',
        ':if ([:len [/interface find where name="fo-wifi-test"]]>0 || [:len [/user find where name="fo-wifi-ci"]]>0 || [:len [/user group find where name="fo-wifi-ci"]]>0 || [:len [/system script find where name="fo-wifi-control"]]>0 || [:len [/system script find where name="fo-wifi-gc"]]>0 || [:len [/tool netwatch find where name="fo-wifi-watchdog"]]>0) do={:error "Wi-Fi infrastructure already exists; refusing to overwrite"}',
        ':if ([:len [/ip address find where network="172.31.250.0"]]>0 || [:len [/ip pool find where name="fo-wifi-test"]]>0 || [:len [/ip dhcp-server find where name="fo-wifi-test"]]>0 || [:len [/ip dhcp-server network find where address="172.31.250.0/24"]]>0) do={:error "test subnet/name already in use"}',
        ':if (![/interface wifi get wifi1 master] || ![/interface wifi get wifi2 master] || [/interface wifi get wifi1 disabled] || [/interface wifi get wifi2 disabled]) do={:error "expected enabled physical wifi1/wifi2"}',
        '/interface bridge add name=fo-wifi-test protocol-mode=none comment=' + ros_string(TAG),
        '/ip address add address=172.31.250.1/24 interface=fo-wifi-test comment=' + ros_string(TAG),
        '/ip pool add name=fo-wifi-test ranges=172.31.250.10-172.31.250.200 comment=' + ros_string(TAG),
        '/ip dhcp-server add name=fo-wifi-test interface=fo-wifi-test address-pool=fo-wifi-test lease-time=2m disabled=no comment=' + ros_string(TAG),
        '/ip dhcp-server network add address=172.31.250.0/24 gateway=172.31.250.1 dns-server="" comment=' + ros_string(TAG),
    ]
    # Insert ahead of established/fasttrack accepts as well as default drops.
    # Each rule matches only the new bridge, which has no physical ports.
    for rule in (
        'chain=input action=drop in-interface=fo-wifi-test',
        'chain=input action=accept in-interface=fo-wifi-test protocol=icmp dst-address=172.31.250.1',
        'chain=input action=accept in-interface=fo-wifi-test protocol=udp src-port=68 dst-port=67',
        'chain=forward action=drop in-interface=fo-wifi-test',
        'chain=forward action=drop out-interface=fo-wifi-test',
    ):
        lines.append('/ip firewall filter add ' + rule + ' comment=' + ros_string(TAG) +
                     ' place-before=[:pick [/ip firewall filter find where dynamic=no] 0]')
    for rule in ('chain=input action=drop in-interface=fo-wifi-test',
                 'chain=forward action=drop in-interface=fo-wifi-test',
                 'chain=forward action=drop out-interface=fo-wifi-test'):
        lines.append('/ipv6 firewall filter add ' + rule + ' comment=' + ros_string(TAG) +
                     ' place-before=[:pick [/ipv6 firewall filter find where dynamic=no] 0]')
    lines += [
        '/system script add name=fo-wifi-control policy=read,write,test dont-require-permissions=yes comment=' + ros_string(TAG) + ' source=$control',
        '/system script add name=fo-wifi-gc policy=read,write,test dont-require-permissions=no comment=' + ros_string(TAG) + ' source=$watchdog',
        '/tool netwatch add name=fo-wifi-watchdog host=127.0.0.1 type=simple interval=15s timeout=1s start-delay=1s startup-delay=15s test-script="/system script run fo-wifi-gc use-script-permissions" comment=' + ros_string('{"token":""}'),
        '/user group add name=fo-wifi-ci policy=ssh,read',
        # Start disabled, import the key, then enable. The password is never used.
        '/user add name=fo-wifi-ci group=fo-wifi-ci disabled=yes address=' + ','.join(sources) +
        ' password=' + ros_string(secrets.token_urlsafe(32)) + ' comment=' + ros_string(TAG),
        '/file add name=fo-wifi-ci.pub type=file contents=' + ros_string(public_key.strip() + '\n'),
        '/user ssh-keys import user=fo-wifi-ci public-key-file=fo-wifi-ci.pub',
        '/file remove [find where name="fo-wifi-ci.pub"]',
        '/user enable [find where name="fo-wifi-ci"]',
        ':put "FO_WIFI_PROVISIONED"',
    ]
    # A single block keeps locals alive for SSH command/import execution.
    return '{\n' + '\n'.join(lines) + '\n}\n'


def render_upgrade():
    control, watchdog = script_sources()
    lines = [
        ':local nextControl ' + _script_literal(control),
        ':local nextWatchdog ' + _script_literal(watchdog),
        ':if ([:typeof [:parse $nextControl]]!="code" || [:typeof [:parse $nextWatchdog]]!="code") do={:error "invalid broker source"}',
        ':local tag ' + ros_string(TAG),
        ':local control [/system script find where name="fo-wifi-control" and comment=$tag]',
        ':local watchdog [/system script find where name="fo-wifi-gc" and comment=$tag]',
        ':local timer [/tool netwatch find where name="fo-wifi-watchdog"]',
        ':if ([:len $control]!=1 || [:len $watchdog]!=1 || [:len $timer]!=1) do={:error "missing owned Wi-Fi broker"}',
        ':local oldControl [/system script get $control source]',
        ':local oldWatchdog [/system script get $watchdog source]',
        ':local state [:deserialize from=json value=[/tool netwatch get $timer comment]]',
        ':if ([:len ($state->"token")]>0 || [/system script job print count-only where script="fo-wifi-control"]>0) do={:error "Wi-Fi broker is busy"}',
        # The new watchdog also cleans leases created by the old control script.
        ':do { /system script set $watchdog source=$nextWatchdog; '
        ':set state [:deserialize from=json value=[/tool netwatch get $timer comment]]; '
        ':if ([:len ($state->"token")]>0 || [/system script job print count-only where script="fo-wifi-control"]>0) do={:error "Wi-Fi broker is busy"}; '
        '/system script set $control source=$nextControl } on-error={ '
        '/system script set $control source=$oldControl; /system script set $watchdog source=$oldWatchdog; '
        ':error "Wi-Fi broker upgrade failed and previous sources were restored" }',
        ':put "FO_WIFI_UPGRADED"',
    ]
    return '{\n' + '\n'.join(lines) + '\n}\n'


def ssh_command(source):
    """RouterOS SSH interprets each input line separately, even inside braces.

    Keep a complete installation in ONE command scope, so local variables stay
    defined and any error prevents the final success marker. Script source has
    already been encoded and contains no literal embedded newlines here.
    """
    lines = [line for line in source.splitlines() if line and not line.startswith('#')]
    if lines[0] != '{' or lines[-1] != '}':
        raise ValueError('Expected one rendered RouterOS block')
    command = '{ ' + '; '.join(lines[1:-1]) + ' }'
    if len(command.encode()) > 65535:
        raise ValueError('RouterOS SSH command exceeds its line length limit')
    return command


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public-key', type=Path)
    parser.add_argument('--source', action='append')
    parser.add_argument('--upgrade', action='store_true', help='Update the two scripts on an idle installed broker')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.upgrade:
        if args.public_key or args.source:
            parser.error('--upgrade does not accept --public-key or --source')
        source = render_upgrade()
    else:
        if not args.public_key or not args.source:
            parser.error('setup requires --public-key and --source')
        source = render(args.public_key.read_text(), args.source)
    with args.output.open('x') as stream:
        args.output.chmod(0o600)
        stream.write(source)
    print('Rendered RouterOS setup: ' + str(args.output))


if __name__ == '__main__':
    main()
