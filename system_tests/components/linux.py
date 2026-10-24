"""Linux runtime and hardware components."""
from pathlib import Path
import json
import subprocess
import time

from reporting.steps import step
from system_tests.component import Component
from system_tests.artifacts import write_json
from system_tests.errors import Failure
from system_tests.contracts import require_identity
from dataclasses import dataclass
from nightly.evidence import scrub_text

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
        response = ctx.dut._shell.run(['python3', '-c', script], label)
        observed = json.loads(response.stdout.decode().strip().splitlines()[-1])
        if observed['arch'] != 'aarch64':
            raise Failure('SSH target is not the AArch64 DUT')
        write_json(ctx.output / f'{label}.json', observed)
        return LinuxIdentity.from_dict(observed)

    @step('Restart Linux and wait for the selected image')
    def reboot(self, expected, old_boot):
        ctx = self.context
        ctx.dut._shell.run(['sudo', '-n', 'systemd-run', '--unit=fo-nightly-reboot-' + ctx.run_id,
                            '--on-active=2s', 'systemctl', 'reboot'], 'request-reboot')
        deadline = min(ctx.deadline, time.time() + 240)
        while time.time() < deadline:
            time.sleep(5)
            try:
                observed = self._identity('after-reboot')
                require_identity(expected, observed.as_dict())
                if observed.boot_id != old_boot:
                    return observed
            except (Failure, subprocess.TimeoutExpired, ValueError):
                continue
        raise Failure('planned reboot did not return the candidate via SSH within 240 seconds')


class Hardware(Component):
    @step('Read the Linux hardware inventory')
    def snapshot(self, checkpoint):
        """Collect once per checkpoint; existing device assertions run in pytest."""
        ctx = self.context
        ctx.dut._shell.run(['udevadm', 'settle', '--timeout=30'], checkpoint + '-udev', timeout=35)
        script = (Path(__file__).resolve().parents[1] / 'checks/linux_inventory.py').read_text()
        result = ctx.dut._shell.run(['sudo', '-n', 'python3', '-c', script], checkpoint + '-inventory', timeout=45)
        snapshot = json.loads(result.stdout.decode().strip().splitlines()[-1])
        write_json(ctx.output / f'{checkpoint}-linux-devices.json', snapshot)
        for name in ('dmesg', 'devices_deferred'):
            value = snapshot.get('diagnostics', {}).get(name, {})
            text = value.get('stdout', '') + value.get('stderr', '') + value.get('error', '')
            (ctx.output / f'{checkpoint}-{name}.txt').write_text(scrub_text(text, ctx.secrets))
        if ctx.reporting is not None:
            ctx.reporting.attach_json('Device inventory', snapshot['devices'])
        return snapshot['devices']
