"""One flash snapshot per recovery case. Only fo-lab can modify or restore it."""
from contextlib import contextmanager, suppress
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure, cleanup_access
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from fone_testing.runtime.steps import step
from fone_testing.sdk import DeviceResources, Lab, Linux

SENDER = Path(__file__).with_name('sender.py')
SENDER_RUNTIME = 240
SENDER_TIMEOUT = SENDER_RUNTIME + 10  # 5 s for systemd to stop the unit and 5 s for SSH.
I2C_FILES = {'normal': 'normal.bin', 'updater': 'updater.py', 'periphery': 'periphery.whl'}
INPUT_LIMITS = {'recovery': 32 * 1024**2, 'normal': 8 * 1024**2, 'updater': 128 * 1024, 'periphery': 4 * 1024**2}


def verified_linux(linux: Linux, expected):
    """Pin the root before standalone mode and check it again after recovery boots Linux."""
    identity = linux.identity('mcu-recovery-linux').as_dict()
    root = linux.shell.run(['findmnt', '-n', '-o', 'UUID', '/'], 'mcu-recovery-root-uuid')
    try:
        identity['root_uuid'] = str(uuid.UUID(root.stdout.decode().splitlines()[-1].strip()))
    except (ValueError, IndexError):
        raise Failure('Missing or invalid Linux root_uuid, refusing I2C writes') from None
    for key, value in expected.items():
        if identity.get(key) != value:
            raise Failure(f'Linux {key} differs from the pinned bench, refusing I2C writes')
    return identity


def inputs(path):
    path = Path(path).resolve()
    value = read_json(path)
    if (not isinstance(value, dict) or type(value.get('schema')) is not int or value['schema'] != 1
            or value.get('hardware') != 'flipper-one' or value.get('target') != 'f2'
            or not re.fullmatch('[0-9a-f]{40}', value.get('source_revision', ''))):
        raise Failure('Recovery inputs require a pinned f2 source revision')
    expected = value.get('expect', {})
    if (expected.get('rp2350_firmware_target') != '2' or expected.get('rp2350_firmware_commit_dirty') != 'false'
            or not re.fullmatch('[0-9a-f]{7,40}', expected.get('rp2350_firmware_commit', ''))
            or not value['source_revision'].startswith(expected['rp2350_firmware_commit'])
            or not expected.get('rp2350_firmware_version')):
        raise Failure('Recovery inputs lack a clean target-2 firmware identity')
    if not all(isinstance(value.get('linux', {}).get(key), str) and value['linux'][key]
               for key in ('BUILD_ID', 'kernel', 'profile', 'root_uuid')):
        raise Failure('Recovery inputs lack the pinned Linux profile identity')
    files = {}
    for name, limit in INPUT_LIMITS.items():
        item = value.get(name, {})
        if (not isinstance(item, dict) or not isinstance(item.get('path'), str)
                or not re.fullmatch('[0-9a-f]{64}', item.get('sha256', ''))):
            raise Failure('Missing pinned recovery artifact: ' + name)
        file = path.parent / item['path']
        if file.is_symlink() or not file.is_file() or not 0 < file.stat().st_size <= limit:
            raise Failure('Invalid recovery artifact path/size: ' + name)
        if hashlib.sha256(file.read_bytes()).hexdigest() != item['sha256']:
            raise Failure('Recovery artifact SHA-256 differs: ' + name)
        files[name] = {'path': file, 'sha256': item['sha256']}
    return {'expect': expected, 'linux': value['linux'], 'files': files}


class McuRecovery(Component):
    def __init__(self, resources: DeviceResources, lab: Lab, manifest: Path):
        super().__init__(resources)
        self.lab = lab
        self.selected = inputs(manifest)
        self.files = self.selected['files']
        self.pending = None

    def _quarantine(self, reason, error):
        self.resources.quarantined = reason + ': ' + str(error)
        with suppress(Exception):
            self.attach(reason, {'error': str(error)})

    @contextmanager
    def cycle(self):
        baseline = None
        failed = False
        self.resources.network = None
        try:
            baseline = self.lab.mcu_recovery('begin')
            yield baseline
        except BaseException:
            failed = True
            raise
        finally:
            # Even a lost begin response can leave a session on the host.
            self.resources.network = None
            # Leave an unconfirmed writer and its snapshot to fo-lab lease cleanup.
            if self.pending is None:
                try:
                    self._restore(baseline)
                except Exception as error:
                    self._quarantine('MCU baseline restoration failed', error)
                    if not failed:
                        raise

    @step('Restore and verify the original flash, MCU identity and slot')
    def _restore(self, baseline):
        receipt = self.lab.mcu_recovery('restore')
        if receipt.get('verified') is not True:
            raise Failure('Unverified MCU recovery baseline')
        if baseline is not None and (
                receipt['flash_sha256'] != baseline['flash_sha256']
                or receipt['boot']['identity'] != baseline['identity']
                or receipt['boot']['slot'] != baseline['boot']['slot']):
            raise Failure('Restored MCU differs from the original snapshot')

    def install(self):
        image = self.files['recovery']
        self.lab.upload('the MCU recovery UF2', image['path'], 'recovery-upload', timeout=120)
        return self.lab.mcu_recovery('load', sha256=image['sha256'])

    def inspect_update(self):
        image = self.files['normal']
        self.lab.upload('the expected MCU BIN', image['path'], 'normal-upload', timeout=120)
        return self.lab.mcu_recovery('inspect', sha256=image['sha256'])

    @step('Check the leased Linux build, kernel, profile and root UUID before I2C writes')
    def verify_linux(self, linux: Linux):
        if self.lab.refresh_network() is None:
            raise Failure('Missing SSH connection after MCU recovery boot')
        return verified_linux(linux, self.selected['linux'])['boot_id']

    @contextmanager
    def i2c_inputs(self, linux: Linux):
        boot_id = self.verify_linux(linux)
        shell = self.resources.shell
        directory = self.resources.remote + '/mcu-recovery-' + uuid.uuid4().hex
        failed = False
        try:
            with self.step('Copy the pinned firmware and official I2C updater to Linux'):
                for name, remote in I2C_FILES.items():
                    shell.upload(directory + '/' + remote, self.files[name]['path'].read_bytes(),
                                 'mcu-recovery-copy-' + name)
                shell.upload(directory + '/sender.py', SENDER.read_bytes(), 'mcu-recovery-copy-sender')
            yield directory
        except BaseException:
            failed = True
            raise
        finally:
            try:
                if self.pending is not None:
                    self._stop_sender(boot_id)
                with self.step('Remove the temporary I2C updater inputs'):
                    shell.run(['rm', '-rf', '--', directory], 'mcu-recovery-remove-inputs',
                              timeout=15, purpose='cleanup')
            except Exception as error:
                reason = 'MCU sender shutdown unconfirmed' if self.pending else 'MCU update input cleanup failed'
                self._quarantine(reason, error)
                if not failed:
                    raise

    def _stop_sender(self, boot_id):
        # SSH may be gone and the suite deadline may have expired. Fence even a
        # delayed launch before checking the whole unit through the leased UART.
        source = (LINUX_REMOTE_ROOT / 'user_update_control.py').read_text()
        deadline = self.resources.deadline
        try:
            with cleanup_access(self.resources):
                self.resources.deadline = time.time() + 180
                replies = self.lab.console_probe(source, self.resources.network,
                                                 request={'owned': [(self.pending, boot_id)]})
        finally:
            self.resources.deadline = deadline
        reply = replies[0] if isinstance(replies, list) and len(replies) == 1 else None
        if (not isinstance(reply, dict) or reply.get('unit') != self.pending
                or reply.get('stopped') is not True or reply.get('fenced') is not True):
            raise Failure('CPU console did not confirm I2C sender shutdown')
        self.pending = None

    @step('Run the official I2C updater operation {action}')
    def updater(self, action, directory):
        if self.pending is not None:
            raise Failure('Previous I2C sender may still be running')
        hashes = {remote: self.files[name]['sha256'] for name, remote in I2C_FILES.items()}
        hashes['sender.py'] = hashlib.sha256(SENDER.read_bytes()).hexdigest()
        if self.resources.remaining(SENDER_TIMEOUT) < SENDER_TIMEOUT:
            raise Failure('Not enough time for the full I2C sender operation and shutdown')
        # Record ownership before SSH can enqueue the sender. A successful wait
        # covers the interrupted sender subprocess too, not just its parent.
        self.pending = 'fone-mcu-update-' + uuid.uuid4().hex + '.service'
        response = self.resources.shell.run(
            ['sudo', '-n', 'systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--unit=' + self.pending,
             '--property=Type=exec', '--property=ExitType=cgroup', '--property=Slice=system.slice',
             '--property=KillMode=control-group', '--property=SendSIGKILL=yes',
             f'--property=RuntimeMaxSec={SENDER_RUNTIME}', '--property=TimeoutStopSec=5s',
             '--property=ExecCondition=/usr/bin/test ! -e /run/' + self.pending + '.cancelled',
             'python3', '-I', '-B', '-u', directory + '/sender.py', action, directory, json.dumps(hashes)],
            'mcu-recovery-' + action, timeout=SENDER_TIMEOUT)
        self.pending = None
        value = json_reply(response.stdout, 'MCU I2C ' + action)
        self.attach('MCU I2C ' + action, value)
        return value
