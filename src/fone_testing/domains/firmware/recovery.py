"""MCU recovery operations; fo-lab owns flash snapshots and their restoration."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import uuid

from fone_testing.infrastructure.lab.lease import read_lease, ssh_network, leased_dut
from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step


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
    result = {**value, 'files': {}}
    for name, limit in (('recovery', 32 * 1024**2), ('normal', 8 * 1024**2),
                        ('updater', 128 * 1024), ('periphery', 4 * 1024**2)):
        item = value.get(name, {})
        if (not isinstance(item, dict) or not isinstance(item.get('path'), str)
                or not re.fullmatch('[0-9a-f]{64}', item.get('sha256', ''))):
            raise Failure('Missing pinned recovery artifact: ' + name)
        file = Path(item['path'])
        if not file.is_absolute():
            file = path.parent / file
        if file.is_symlink() or not file.is_file() or not 0 < file.stat().st_size <= limit:
            raise Failure('Invalid recovery artifact path/size: ' + name)
        payload = file.read_bytes()
        if hashlib.sha256(payload).hexdigest() != item['sha256']:
            raise Failure('Recovery artifact SHA-256 differs: ' + name)
        result['files'][name] = {'path': file, 'sha256': item['sha256'], 'bytes': len(payload)}
    return result


class McuRecovery(Component):
    @step('Back up the original MCU flash and Data')
    def backup(self):
        ctx = self.context
        ctx.network = None
        ctx.initial = ctx.dut.lab._ready('mcu-standalone', ctx.output / 'recovery-ready.json')
        self.begin_attempted = True
        self.baseline = ctx.dut.lab.mcu_recovery('begin')
        return self.baseline

    @step('Invalidate MCU boot metadata: {fault}')
    def invalidate(self, fault):
        return self.context.dut.lab.mcu_recovery('invalidate', scenario=fault)

    @step('Install the single recovery UF2 and boot MCU A')
    def install(self):
        image = self.selected['files']['recovery']
        lab = self.context.dut.lab
        lab.upload('the MCU recovery UF2', image['path'], 'recovery-upload', timeout=120)
        return lab.mcu_recovery('load', sha256=image['sha256'])

    @step('Read the recovered MCU identity')
    def identity(self):
        from .parsers import identity
        return self.context.dut.mcu._check(
            'device_info', identity, self.selected['expect'],
            self.baseline['identity']['rp2350_hardware_uid'], checkpoint='recovered')

    @step('Reboot MCU normally')
    def reboot(self):
        return self.context.dut.lab.mcu_recovery('reboot')

    @step('Read back recovery A, partition table and Data')
    def inspect_recovery(self):
        return self.context.dut.lab.mcu_recovery(
            'inspect-recovery', sha256=self.selected['files']['recovery']['sha256'])

    @step('Boot the pinned Linux profile automatically')
    def boot_linux(self):
        ctx = self.context
        selection = ctx.dut.lab.mcu_recovery('linux')
        ctx.network = ssh_network(leased_dut(read_lease()))
        identity = ctx.dut.linux.identity('mcu-recovery-linux').as_dict()
        root = ctx.shell.run(['findmnt', '-n', '-o', 'UUID', '/'], 'mcu-recovery-root-uuid')
        identity['root_uuid'] = root.stdout.decode().strip().splitlines()[-1]
        if any(identity.get(key) != value for key, value in self.selected['linux'].items()):
            raise Failure('Linux identity differs from the pinned bench; refusing I2C writes')
        return {'selection': selection, 'identity': identity}

    @contextmanager
    def i2c_inputs(self):
        ctx = self.context
        directory = ctx.remote + '/mcu-recovery-' + uuid.uuid4().hex
        files = []
        failed = False
        try:
            with self.step('Copy the pinned firmware and official I2C updater to Linux'):
                ctx.shell.run(['mkdir', '-p', directory], 'mcu-recovery-create-workspace')
                for name, remote in (('normal', 'normal.bin'), ('updater', 'updater.py'), ('periphery', 'periphery.whl')):
                    target = directory + '/' + remote
                    files.append(target)
                    ctx.shell.upload(target, self.selected['files'][name]['path'].read_bytes(),
                                     'mcu-recovery-copy-' + name)
                files.append(directory + '/sender.py')
                ctx.shell.upload(files[-1], (AGENTS_ROOT / 'mcu_recovery.py').read_bytes(), 'mcu-recovery-copy-sender')
            yield directory
        except BaseException:
            failed = True
            raise
        finally:
            if files:
                try:
                    with self.step('Remove the temporary I2C updater inputs'):
                        ctx.shell.run(['rm', '-f', '--', *files], 'mcu-recovery-remove-inputs')
                        ctx.shell.run(['rmdir', '--', directory], 'mcu-recovery-remove-directory')
                except Exception as error:
                    self.attach('I2C input cleanup failed', {'error': str(error)})
                    if not failed:
                        raise

    @step('Run the official I2C updater operation: {action}')
    def updater(self, action, directory):
        hashes = {remote: self.selected['files'][name]['sha256'] for name, remote in
                  (('normal', 'normal.bin'), ('updater', 'updater.py'), ('periphery', 'periphery.whl'))}
        hashes['sender.py'] = hashlib.sha256((AGENTS_ROOT / 'mcu_recovery.py').read_bytes()).hexdigest()
        response = self.context.shell.run(
            ['sudo', '-n', 'timeout', '--kill-after=5', '240', 'python3', '-u', directory + '/sender.py',
             action, directory, json.dumps(hashes)], 'mcu-recovery-' + action, timeout=250)
        value = json_reply(response.stdout, 'MCU I2C ' + action)
        self.attach('MCU I2C ' + action, value)
        return value

    @step('Power Linux off cleanly and observe the automatic MCU commit')
    def commit(self):
        value = self.context.dut.lab.mcu_recovery('commit')
        self.context.network = None
        return value

    @step('Read back the committed B image, A header, partition table and Data')
    def inspect_update(self):
        image = self.selected['files']['normal']
        self.context.dut.lab.upload('the expected MCU BIN', image['path'], 'normal-upload', timeout=120)
        return self.context.dut.lab.mcu_recovery('inspect', sha256=image['sha256'])

    @contextmanager
    def cycle(self, manifest):
        self.selected = inputs(manifest)
        self.begin_attempted = False
        self.baseline = None
        failed = False
        try:
            yield self
        except BaseException:
            failed = True
            raise
        finally:
            if self.begin_attempted:
                try:
                    with self.step('Restore the bench baseline and independently verify the original flash'):
                        receipt = self.context.dut.lab.mcu_recovery('restore')
                        if (receipt.get('verified') is not True or (self.baseline is not None
                                and receipt.get('flash_sha256') != self.baseline.get('flash_sha256'))):
                            raise Failure('Baseline restoration does not match the original snapshot')
                except Exception as error:
                    self.context.quarantined = 'MCU recovery baseline return was not confirmed'
                    self.attach('Bench restoration failed', {'error': str(error)})
                    if not failed:
                        raise Failure(self.context.quarantined) from error
                finally:
                    self.context.network = None
