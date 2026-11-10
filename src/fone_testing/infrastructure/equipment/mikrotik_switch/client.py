"""A narrow switch broker API; management VLANs and arbitrary CLI are not exposed."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace
import uuid

from fone_testing.infrastructure.equipment.mikrotik.client import SSHTransport, ros_string
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step


class SwitchError(RuntimeError):
    pass


class SwitchTransport(SSHTransport):
    @classmethod
    def from_environment(cls):
        names = ['FONE_SWITCH_' + n for n in ('HOST', 'USER', 'IDENTITY', 'KNOWN_HOSTS')]
        if any(not os.environ.get(n) for n in names):
            raise SwitchError('Switch infrastructure requires ' + ', '.join(names))
        if any(not Path(os.environ[n]).is_file() for n in names[2:]):
            raise SwitchError('Switch identity and pinned host key must be provisioned files')
        return cls(*(os.environ[n] for n in names))

    def __call__(self, request):
        encoded = ros_string(json.dumps(request, separators=(',', ':')))
        command = ':global foVlanRequest ' + encoded + '; /system script run fo-vlan-control use-script-permissions'
        try:
            response = subprocess.run([*self.argv, command], capture_output=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired):
            raise SwitchError('Switch SSH request failed or timed out; watchdog remains armed') from None
        if response.returncode:
            raise SwitchError('Switch SSH failed; check pinned host key and account')
        for line in reversed(response.stdout.decode(errors='replace').splitlines()):
            if line.startswith('FO_VLAN '):
                try:
                    value = json.loads(line[8:])
                except ValueError:
                    break
                if isinstance(value, dict) and value.get('request') == request['request']:
                    return value
        raise SwitchError('Switch returned no matching broker response')


@dataclass(frozen=True)
class VLAN:
    vlan_id: int
    access_ports: tuple[str, ...]
    tagged_ports: tuple[str, ...]
    bridge: str


class SwitchVLANs(Component):
    def __init__(self, transport, *, ttl=300, reporting=None):
        super().__init__(SimpleNamespace(reporting=reporting))
        self._ttl(ttl)
        self.transport, self.ttl = transport, ttl
        self.token = uuid.uuid4().hex
        self.acquired = False
        self.info = None
        self.vlans = {}

    @staticmethod
    def _ttl(value):
        if type(value) is not int or not 30 <= value <= 900:
            raise ValueError('Switch lease TTL must be 30..900 seconds')

    def _call(self, operation, **values):
        request = {'operation': operation, 'token': self.token, 'request': uuid.uuid4().hex, **values}
        response = self.transport(request)
        if response.get('request') != request['request'] or response.get('ok') is not True:
            raise SwitchError('Switch broker rejected ' + operation + ': ' + str(response.get('error', 'invalid response')))
        result = response.get('result')
        if not isinstance(result, dict):
            raise SwitchError('Switch broker returned a malformed result')
        return result

    def _owned(self):
        if not self.acquired:
            raise SwitchError('Use SwitchVLANs in a fixture or context manager')

    @step('Acquire an exclusive expiring test VLAN lease on the stand switch')
    def __enter__(self):
        try:
            self.info = self._call('acquire', ttl=self.ttl)
            self.acquired = True
            return self
        except BaseException:
            try:
                self._call('release')
            except Exception:
                pass
            raise

    @step('Create an isolated test VLAN on explicitly reserved access ports')
    def create(self, vlan_id, *access_ports, tagged_ports=None):
        self._owned()
        if type(vlan_id) is not int or not self.info['vlan_min'] <= vlan_id <= self.info['vlan_max']:
            raise ValueError('VLAN ID is outside the provisioned test range')
        if tagged_ports is not None and not isinstance(tagged_ports, (list, tuple)):
            raise ValueError('Tagged ports must be a sequence of provisioned trunk names')
        tags = (self.info['trunk'],) if tagged_ports is None else tuple(tagged_ports)
        if (not tags or any(not isinstance(p, str) for p in tags) or self.info['trunk'] not in tags or len(set(tags)) != len(tags)
                or any(p not in self.info.get('trunk_ports', [self.info['trunk']]) for p in tags)
                or (not access_ports and len(tags) < 2)):
            raise ValueError('Tagged ports must be provisioned trunks; a tagged-only VLAN needs two trunks')
        if (any(not isinstance(p, str) or not re.fullmatch(r'ether[1-9][0-9]*', p)
                       or p not in self.info['access_ports'] for p in access_ports)
                or len(set(access_ports)) != len(access_ports)):
            raise ValueError('Access ports must be distinct provisioned test ports')
        if vlan_id in self.vlans:
            raise ValueError('VLAN already belongs to this lease')
        options = {} if tagged_ports is None else {'tagged_ports': list(tags)}
        result = self._call('create', vlan_id=vlan_id, ports=list(access_ports), **options)
        vlan = VLAN(result['vlan_id'], tuple(result['access_ports']), tuple(result['tagged_ports']), result['bridge'])
        if (vlan.vlan_id != vlan_id or vlan.access_ports != tuple(access_ports)
                or vlan.bridge != self.info['bridge'] or vlan.tagged_ports != tags):
            raise SwitchError('Switch allocated a different VLAN or port set')
        self.vlans[vlan_id] = vlan
        self.attach('Created test VLAN', result)
        return vlan

    @step('Remove an owned test VLAN and its access-port bindings')
    def remove(self, vlan):
        self._owned()
        if not isinstance(vlan, VLAN) or self.vlans.get(vlan.vlan_id) is not vlan:
            raise ValueError('VLAN does not belong to this controller')
        self._call('remove', vlan_id=vlan.vlan_id)
        del self.vlans[vlan.vlan_id]

    @step('Read owned VLANs and renew the bounded lease when requested')
    def status(self):
        self._owned()
        value = self._call('status')
        self.attach('Owned VLAN state', value)
        return value

    @step('Renew the test VLAN lease')
    def renew(self):
        self._owned()
        return self._call('renew', ttl=self.ttl)

    @step('Remove owned VLANs and restore the original uplink frame policy')
    def close(self):
        if self.acquired:
            result = self._call('release')
            if result.get('restored') is not True:
                raise SwitchError('Switch did not confirm complete restoration')
            self.acquired = False
            self.vlans.clear()

    def __exit__(self, *_):
        self.close()


def vlan_configuration(value):
    """Static topology validation; server allowlists remain authoritative."""
    if not isinstance(value, dict) or value.keys() - {'vlan_id', 'access_ports', 'tagged_ports'}:
        raise ValueError('Switch topology supports only VLAN ID and endpoint port lists')
    vid, ports = value.get('vlan_id'), value.get('access_ports', [])
    tags = value.get('tagged_ports')
    if type(vid) is not int or not 2 <= vid <= 4094:
        raise ValueError('Invalid switch VLAN ID')
    if not isinstance(ports, list) or (tags is not None and not isinstance(tags, list)):
        raise ValueError('Switch ports must be lists')
    for group in [ports, *([tags] if tags is not None else [])]:
        if any(not isinstance(p,str) or not re.fullmatch('ether[1-9][0-9]*',p) for p in group):
            raise ValueError('Invalid physical switch port')
        if len(set(group)) != len(group):
            raise ValueError('Duplicate switch port')
    if not ports and (tags is None or len(tags)<2):
        raise ValueError('VLAN needs an access endpoint or two tagged trunks')
    if tags is not None and set(tags) & set(ports):
        raise ValueError('A switch port cannot be both tagged and untagged')
    return value
