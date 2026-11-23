"""Linux runtime and hardware components."""
from dataclasses import dataclass

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.reporting.evidence.redaction import scrub_text
from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step


@dataclass(frozen=True)
class LinuxIdentity:
    build_id: str
    kernel: str
    profile: str
    arch: str
    boot_id: str

    @classmethod
    def from_dict(cls, value):
        return cls(value['BUILD_ID'], value['kernel'], value['profile'], value['arch'], value['boot_id'])

    def as_dict(self):
        return {'BUILD_ID': self.build_id, 'kernel': self.kernel, 'profile': self.profile,
                'arch': self.arch, 'boot_id': self.boot_id}


class Linux(Component):
    @step('Read Linux runtime identity')
    def identity(self, label: str) -> LinuxIdentity:
        return self._identity(label)

    def _identity(self, label):
        ctx = self.context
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
        if observed['arch'] != 'aarch64':
            raise Failure('SSH target is not the AArch64 DUT')
        write_json(ctx.output / f'{label}.json', observed)
        return LinuxIdentity.from_dict(observed)


class Hardware(Component):
    @step('Read the Linux hardware inventory at checkpoint {checkpoint}')
    def snapshot(self, checkpoint):
        """Collect once per checkpoint; existing device assertions run in pytest."""
        ctx = self.context
        with self.step('Wait for udev to finish device registration'):
            ctx.shell.run(['udevadm', 'settle', '--timeout=30'], checkpoint + '-udev', timeout=35)
        with self.step('Collect devices, drivers and sysfs readings on the DUT'):
            script = (AGENTS_ROOT / 'inventory.py').read_text()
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
