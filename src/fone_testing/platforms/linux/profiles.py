import json
import re
from pathlib import Path

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.platforms.linux.remote.profiles import Profile
from fone_testing.runtime.component import Component
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from fone_testing.runtime.steps import step


def parse_listing(text):
    # Decode the listing format used by flipctl-slint boot::parse_listing.
    started = False
    profiles = []
    for line in text.splitlines():
        line = line.strip()
        if not started:
            started = line.startswith('NAME')
            if started:
                header = set(line.split())
                if not {'NAME', 'ID'} <= header or not {'KIND', 'TYPE'} & header:
                    raise ValueError('Incomplete product profile catalog header')
            continue
        if not line:
            continue
        columns = re.split(r'\s{2,}', line)
        booted = len(columns) > 1 and columns[1] == '<- booted'
        base = 2 if booted else 1
        if len(columns) <= base or columns[base] != 'profile':
            if re.search(r'(?:^|\s)profile(?:\s|$)', line):
                raise ValueError('Malformed product profile row')
            continue  # Stocks/snapshots are not bootable product profiles.
        if len(columns) <= base + 3 or not columns[0].startswith('@') or not columns[base + 1].isdigit():
            raise ValueError('Malformed product profile row')
        profiles.append({'name': columns[0], 'booted': booted, 'id': columns[base + 1]})
    if not started or len({p['name'] for p in profiles}) != len(profiles):
        raise ValueError('Missing or ambiguous product profile catalog')
    return profiles


def entry_profile(entry):
    options = entry.get('fields', {}).get('options', [])
    if len(options) != 1:
        return None
    found = re.findall(r'(?:^|\s)rootflags=([^\s]+)', options[0])
    if len(found) != 1:
        return None
    roots = re.findall(r'(?:^|,)subvol=/?(@[^,\s]+)', found[0])
    return roots[0] if len(roots) == 1 else None


class Profiles(Component):
    @step('Read the booted product profile, catalog and boot entries')
    def snapshot(self):
        source = (LINUX_REMOTE_ROOT / 'profiles.py').read_text()
        response = self.resources.shell.run(['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
                                           'python3', '-c', source], 'product-profiles', timeout=60,
                                          script='profiles.py')
        value = json_reply(response.stdout, 'product-profiles')
        value['profiles'] = parse_listing(value['listing'])
        self.attach('Product profile catalog and boot entries', value)
        return value


    @step('Upload and install the Router stock archive')
    def install_router(self, build: str, pack: dict, archive: Path) -> dict:
        ctx = self.resources
        remote = f'{ctx.remote}/{Profile.ROUTER}_{build}_stock_inc_pack.zst'
        pending = None
        try:
            ctx.shell.upload(remote, archive.read_bytes(), 'upload-router-stock')
            source = (LINUX_REMOTE_ROOT / 'profiles.py').read_text()
            reply = ctx.shell.run(
                ['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
                 'python3', '-c', source, 'install-router'],
                'install-router-profile', input=json.dumps({'pack': pack, 'archive': remote}).encode(),
                timeout=180, check=False, script='profiles.py',
            )
            result = json_reply(reply.stdout, 'install-router-profile')
            self.attach('Router profile installation', result)
            return {**result, 'exit_code': reply.returncode}
        except BaseException as error:
            pending = error
            raise
        finally:
            try:
                ctx.shell.run(['rm', '-f', remote], 'remove-router-stock-upload', timeout=15, purpose='cleanup')
            except Exception as error:
                if pending is None:
                    raise
                pending.add_note('Router upload cleanup failed: ' + str(error))
