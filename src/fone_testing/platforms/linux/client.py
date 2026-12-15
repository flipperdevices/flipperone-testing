"""Linux runtime and hardware components."""
from dataclasses import dataclass
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.reporting.evidence.redaction import scrub_text
from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from fone_testing.runtime.steps import step
from fone_testing.runtime.resources import DeviceResources
from fone_testing.infrastructure.transports.commands import Ssh
from fone_testing.platforms.linux.helpers import LinuxHelper
from fone_testing.platforms.linux.workloads import Workloads
from fone_testing.platforms.linux.storage import Storage
from fone_testing.platforms.linux.ethernet import Ethernet
from fone_testing.platforms.linux.wifi import WifiClient
from fone_testing.platforms.linux.profiles import Profiles
from fone_testing.platforms.linux.network_links import AccessPoint, NetworkLinks
from fone_testing.platforms.linux.kodi import Kodi


@dataclass(frozen=True)
class LinuxIdentity:
    build_id: str
    kernel: str
    profile: str
    arch: str
    boot_id: str

    @classmethod
    def from_dict(cls, value: dict) -> "LinuxIdentity":
        return cls(value['BUILD_ID'], value['kernel'], value['profile'], value['arch'], value['boot_id'])

    def as_dict(self) -> dict[str, str]:
        return {'BUILD_ID': self.build_id, 'kernel': self.kernel, 'profile': self.profile,
                'arch': self.arch, 'boot_id': self.boot_id}


class Linux(Component):
    def __init__(self, resources: DeviceResources):
        super().__init__(resources)
        self.hardware: Hardware = Hardware(resources)
        self.helpers: LinuxHelper = LinuxHelper(resources)
        self.workloads: Workloads = Workloads(resources)
        self.storage: Storage = Storage(resources, self.workloads)
        self.ethernet: Ethernet = Ethernet(resources)
        self.wifi: WifiClient = WifiClient(resources)
        self.profiles: Profiles = Profiles(resources)
        self.access_point: AccessPoint = AccessPoint(resources)
        self.kodi: Kodi = Kodi(resources)

    @property
    def shell(self) -> Ssh:
        """The active SSH transport, including direct-SSH profile handovers."""
        return self.resources.shell

    def network_links(self, topology: dict, *, router=None) -> NetworkLinks:
        return NetworkLinks(self.resources, topology, router=router)

    @step('Request a Linux reboot')
    def request_reboot(self) -> None:
        unit = 'fone-nightly-reboot-' + self.resources.run_id + '-' + uuid.uuid4().hex[:10]
        self.resources.shell.run(['sudo', '-n', 'systemd-run', '--unit=' + unit,
                                  '--on-active=2s', 'systemctl', 'reboot'], 'request-reboot')

    @step('Read Linux runtime identity')
    def identity(self, label: str = 'linux-identity') -> LinuxIdentity:
        ctx = self.resources
        script = (
            'import json,platform,pathlib,re; '
            'p=pathlib.Path; '
            'v=dict(l.split("=",1) for l in p("/etc/os-release").read_text().splitlines() '
            'if "=" in l and not l.startswith("#")); '
            'm=p("/proc/mounts").read_text(); '
            'root=next(l.split()[3] for l in m.splitlines() if l.split()[1]=="/"); '
            'profile=re.search(r"(?:^|,)subvol=/@([^,]+)",root); '
            'print(json.dumps({"BUILD_ID":v.get("BUILD_ID","").strip(chr(34)), '
            '"kernel":platform.release(),"arch":platform.machine(), '
            '"profile":profile.group(1) if profile else "", '
            '"boot_id":p("/proc/sys/kernel/random/boot_id").read_text().strip()}))'
        )
        response = ctx.shell.run(['python3', '-c', script], label, script='linux-identity')
        observed = json_reply(response.stdout, label)
        write_json(ctx.output / f'{label}.json', observed)
        return LinuxIdentity.from_dict(observed)


class Hardware(Component):
    @step('Read the Linux hardware inventory at checkpoint {checkpoint}')
    def snapshot(self, checkpoint):
        """Collect once per checkpoint; existing device assertions run in pytest."""
        ctx = self.resources
        with self.step('Wait for udev to finish device registration'):
            ctx.shell.run(['udevadm', 'settle', '--timeout=30'], checkpoint + '-udev', timeout=35)
        with self.step('Collect devices, drivers and sysfs readings on the DUT'):
            script = (LINUX_REMOTE_ROOT / 'inventory.py').read_text()
            label = checkpoint + '-inventory'
            result = ctx.shell.run(['sudo', '-n', 'python3', '-c', script], label, timeout=45, script='inventory.py')
            snapshot = json_reply(result.stdout, label)
        write_json(ctx.output / f'{checkpoint}-linux-devices.json', snapshot)
        for name in ('dmesg', 'devices_deferred'):
            value = snapshot.get('diagnostics', {}).get(name, {})
            text = value.get('stdout', '') + value.get('stderr', '') + value.get('error', '')
            (ctx.output / f'{checkpoint}-{name}.txt').write_text(scrub_text(text, ctx.secrets))
        if ctx.reporting is not None:
            ctx.reporting.attach_json('Device inventory', snapshot['devices'])
        return snapshot['devices']
