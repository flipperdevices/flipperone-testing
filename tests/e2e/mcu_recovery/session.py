"""One flash snapshot per recovery case. Only fo-lab can modify or restore it."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step
from fone_testing.sdk import DeviceResources, Lab, Linux

SENDER = Path(__file__).with_name('sender.py')
I2C_FILES = {'normal': 'normal.bin', 'updater': 'updater.py', 'periphery': 'periphery.whl'}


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
    for name, limit in (('recovery', 32 * 1024**2), ('normal', 8 * 1024**2),
                        ('updater', 128 * 1024), ('periphery', 4 * 1024**2)):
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
            try:
                with self.step('Restore and verify the original flash, MCU identity and slot'):
                    receipt = self.lab.mcu_recovery('restore')
                    if receipt.get('verified') is not True:
                        raise Failure('Unverified MCU recovery baseline')
                    if baseline is not None and (
                            receipt['flash_sha256'] != baseline['flash_sha256']
                            or receipt['boot']['identity'] != baseline['identity']
                            or receipt['boot']['slot'] != baseline['boot']['slot']):
                        raise Failure('Restored MCU differs from the original snapshot')
            except Exception as error:
                self.resources.quarantined = 'MCU baseline restoration failed: ' + str(error)
                self.attach('Bench restoration failed', {'error': str(error)})
                if not failed:
                    raise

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
        identity = linux.identity('mcu-recovery-linux').as_dict()
        root = self.resources.shell.run(['findmnt', '-n', '-o', 'UUID', '/'], 'mcu-recovery-root-uuid')
        identity['root_uuid'] = root.stdout.decode().strip().splitlines()[-1]
        for key, expected in self.selected['linux'].items():
            if identity.get(key) != expected:
                raise Failure(f'Linux {key} differs from the pinned bench, refusing I2C writes')

    @contextmanager
    def i2c_inputs(self, linux: Linux):
        self.verify_linux(linux)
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
                with self.step('Remove the temporary I2C updater inputs'):
                    shell.run(['rm', '-rf', '--', directory], 'mcu-recovery-remove-inputs',
                              timeout=15, purpose='cleanup')
            except Exception as error:
                self.resources.quarantined = 'MCU update input cleanup failed: ' + str(error)
                self.attach('I2C input cleanup failed', {'error': str(error)})
                if not failed:
                    raise

    @step('Run the official I2C updater operation {action}')
    def updater(self, action, directory):
        hashes = {remote: self.files[name]['sha256'] for name, remote in I2C_FILES.items()}
        hashes['sender.py'] = hashlib.sha256(SENDER.read_bytes()).hexdigest()
        response = self.resources.shell.run(
            ['sudo', '-n', 'timeout', '--kill-after=5', '240', 'python3', '-I', '-B', '-u',
             directory + '/sender.py', action, directory, json.dumps(hashes)],
            'mcu-recovery-' + action, timeout=250)
        value = json_reply(response.stdout, 'MCU I2C ' + action)
        self.attach('MCU I2C ' + action, value)
        return value
