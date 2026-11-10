"""Two independent endpoints, byte integrity and observed DUT ingress/egress."""
from contextlib import ExitStack
import ipaddress
import json
from pathlib import Path
import re
import secrets
import shlex

from fone_testing.infrastructure.transports.json_process import JsonProcess
from fone_testing.runtime.component import Component
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step

SIZE = 4 * 1024 * 1024


def configuration(value):
    if value.get('schema') != 1 or value.get('mode') != 'lan-bridge':
        raise ValueError('Forwarding requires schema1 and an explicit lan-bridge topology')
    for name in ('ethernet', 'wifi'):
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,15}', value.get('dut', {}).get(name, '')):
            raise ValueError('Invalid DUT forwarding interface')
    if value['dut']['ethernet'] == value['dut']['wifi']:
        raise ValueError('Forwarding needs two distinct DUT interfaces')
    for name in ('wired', 'wireless'):
        peer = value.get(name, {})
        ipaddress.IPv4Address(peer['address'])
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,15}', peer.get('interface', '')):
            raise ValueError('Invalid endpoint data interface')
        ssh = peer['ssh']
        ipaddress.IPv4Address(ssh['address'])
        if not re.fullmatch(r'[a-z_][a-z0-9_-]*', ssh['username']):
            raise ValueError('Invalid endpoint SSH username')
        if not 1 <= ssh.get('port', 22) <= 65535:
            raise ValueError('Invalid endpoint SSH port')
        for key in ('identity', 'known_hosts'):
            if not Path(ssh[key]).is_file():
                raise ValueError('Forwarding endpoint needs an existing ' + key + ' file')
    if value['wired']['address'] == value['wireless']['address']:
        raise ValueError('Forwarding endpoints must have different data addresses')
    if value['wired']['ssh']['address'] == value['wireless']['ssh']['address']:
        raise ValueError('Forwarding requires two independent endpoint management hosts')
    if 'switch' in value:
        from fone_testing.infrastructure.equipment.mikrotik_switch.client import (
            vlan_configuration, SwitchTransport, SwitchError)
        vlan_configuration(value['switch'])
        try:
            SwitchTransport.from_environment()
        except SwitchError as error:
            raise ValueError(str(error)) from None
    return value


def peer_argv(peer, command):
    network = peer['ssh']
    return ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'UserKnownHostsFile=' + network['known_hosts'], '-o', 'ConnectTimeout=5',
            '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2',
            '-o', 'IdentitiesOnly=yes', '-i', network['identity'], '-p', str(network.get('port', 22)),
            network['username'] + '@' + network['address'], shlex.join(command)]


class Forwarding(Component):
    @step('Verify the Router profile and independent forwarding endpoints')
    def preflight(self, topology):
        topology = configuration(topology)
        identity = self.context.dut.linux.identity('forwarding-profile')
        assert identity.profile == 'Router', 'Forwarding scenario requires the prepared Router product profile'
        management = self.context.network['address']
        assert all(peer['ssh']['address'] != management for peer in
                   (topology['wired'], topology['wireless'])), 'A data endpoint cannot be the DUT itself'
        source = (AGENTS_ROOT / 'forwarding.py').read_text()
        # Route lookup at both endpoints must use the named physical data device.
        # Management SSH remains independent; no default route is changed here.
        check = ('import json,subprocess,sys,pathlib; q=json.loads(sys.argv[1]); '
                 'r=json.loads(subprocess.check_output('
                 '["ip","-j","route","get",q["destination"],"from",q["source"]]))[0]; '
                 'r["wireless"]=pathlib.Path("/sys/class/net",q["interface"],"phy80211").exists(); '
                 'r["wifi_link"]=subprocess.check_output(["iw","dev",q["interface"],"link"]).decode() '
                 'if r["wireless"] else ""; print(json.dumps(r))')
        self.peer_links = {}
        for name, other in (('wired', 'wireless'), ('wireless', 'wired')):
            peer = topology[name]
            request = {'source': peer['address'], 'destination': topology[other]['address'], 'interface': peer['interface']}
            with JsonProcess(peer_argv(peer, ['python3', '-c', check, json.dumps(request)])) as process:
                route = process.read()
                process.finish()
            assert route.get('dev') == peer['interface'], f'{name}: endpoint route bypasses the required data interface'
            assert route.get('wireless') == (name == 'wireless'), f'{name}: incorrect physical endpoint interface type'
            self.peer_links[name] = route.get('wifi_link', '')
            self.attach(name + ' data route', route)
        return source

    @step('Forward a verified finite payload through the DUT LAN interfaces')
    def transfer(self, topology, direction):
        if direction not in ('ethernet-to-wifi', 'wifi-to-ethernet'):
            raise ValueError('Invalid Ethernet/Wi-Fi direction')
        source = self.preflight(topology)
        first, second = ('wired', 'wireless') if direction == 'ethernet-to-wifi' else ('wireless', 'wired')
        sender, receiver = topology[first], topology[second]
        interfaces = [topology['dut'][name] for name in
                      (('ethernet', 'wifi') if first == 'wired' else ('wifi', 'ethernet'))]
        nonce = secrets.token_hex(32)
        request = {'role': 'server', 'address': receiver['address'], 'port': 0, 'size': SIZE, 'nonce': nonce}
        with ExitStack() as resources:
            with self.step('Start a bounded receiver on the remote data interface'):
                server = resources.enter_context(JsonProcess(peer_argv(receiver,
                    ['python3', '-u', '-c', source, json.dumps(request)])))
                ready = server.read()
                if (ready.get('ready') is not True or type(ready.get('port')) is not int
                        or not 1 <= ready['port'] <= 65535):
                    raise RuntimeError('Forwarding receiver did not confirm readiness')
                port = ready['port']
            with self.step('Observe the exact TCP flow on DUT Ethernet and Wi-Fi interfaces'):
                observe = {'role': 'observe', 'interfaces': interfaces, 'source': sender['address'],
                           'destination': receiver['address'], 'port': port, 'size': SIZE + 32,
                           'wifi': topology['dut']['wifi']}
                command = shlex.join(['sudo', '-n', 'python3', '-u', '-c', source, json.dumps(observe)])
                monitor = resources.enter_context(JsonProcess(self.context.shell._argv(command), env=self.context.env))
                observation = monitor.read()
                assert observation.get('ready') is True, 'DUT flow observer did not start'
                bssid = observation.get('bssid')
                assert bssid and ('connected to ' + bssid) in self.peer_links['wireless'].lower(), 'Wi-Fi peer is not associated with the DUT AP'
            with self.step('Transfer a finite payload from the independent source endpoint'):
                send = {**request, 'role': 'client', 'address': sender['address'],
                        'destination': receiver['address'], 'port': port}
                with JsonProcess(peer_argv(sender, ['python3', '-u', '-c', source, json.dumps(send)])) as client:
                    sent = client.read()
                    client.finish()
                received = server.read()
                server.finish()
                observed = monitor.read()
                monitor.finish()
            with self.step('Verify byte integrity and complete ingress and egress through the DUT'):
                self.attach('Forwarding payload integrity', {'direction': direction, 'sent': sent, 'received': received})
                self.attach('DUT flow observations', observed)
                assert sent.get('bytes') == received.get('bytes') == SIZE, 'Forwarding transferred an incomplete payload'
                assert isinstance(sent.get('sha256'), str) and re.fullmatch('[0-9a-f]{64}', sent['sha256']), 'Missing sender integrity digest'
                assert sent['sha256'] == received.get('sha256'), 'Forwarding corrupted the payload'
                assert set(interfaces) <= observed.get('interfaces', {}).keys(), 'Observer omitted one of the DUT interfaces'
                assert observed['interfaces'][interfaces[0]]['ingress_payload_bytes'] >= SIZE + 32
                assert observed['interfaces'][interfaces[1]]['egress_payload_bytes'] >= SIZE + 32
                return {'sent': sent, 'received': received, 'observed': observed}
