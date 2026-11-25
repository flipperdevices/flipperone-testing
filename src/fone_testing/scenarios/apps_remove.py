#!/usr/bin/env python3
"""Discover and uninstall a test-owned user app through the app manager (stdlib only)."""
import os
from pathlib import Path
import pwd
import shutil
import sys
import uuid

import _panel


def app_remove(panel):
    """Discover and remove only a uniquely owned script, preserving an adjacent file."""
    uid, home, env = _panel.service_environment()
    token = 'qa-' + uuid.uuid4().hex
    folder = home / 'Apps' / token
    key = token + '-probe'
    data = Path(env.get('XDG_DATA_HOME', str(home / '.local/share'))) / 'flipctl/apps' / key
    cache = Path(env.get('XDG_CACHE_HOME', str(home / '.cache'))) / 'flipctl/bundles' / key
    sentinel = folder / 'executed'
    script = folder / 'probe.fap.py'
    neighbor = folder / 'keep.txt'
    owned = (folder, data, cache)
    created_parents = []
    if any(path.exists() for path in owned):
        raise RuntimeError('Unique app fixture already exists')
    try:
        with _panel.step('Create a test-owned user app with its data, cache and an adjacent file'):
            for path in owned:
                missing = []
                parent = path
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for parent in reversed(missing):
                    parent.mkdir(mode=0o755)
                    os.chown(parent, uid, pwd.getpwuid(uid).pw_gid)
                    created_parents.append(parent)
            script.write_text('# /// flipctl\n# name = "QA discovery fixture"\n# ///\n'
                              'from pathlib import Path\nPath(' + repr(str(sentinel)) + ').touch()\n')
            neighbor.write_bytes(b'preserve unrelated app folder content\n')
            for path in (script, neighbor):
                os.chown(path, uid, -1)
            for path in (data, cache):
                (path / 'owned-marker').write_bytes(b'owned app state')
        with _panel.step('List the installed apps through the app manager'):
            found = [item for item in panel.installed_apps() if item['key'] == key]
        with _panel.step('Remove the app through the app manager'):
            removed = panel.remove_app(key)
        with _panel.step('List the installed apps again and inspect the app, data, cache and adjacent files'):
            after = panel.installed_apps()
            return {'discovered': found, 'remove': removed,
                    'listed_after': any(item['key'] == key for item in after),
                    'file_removed': not script.exists(), 'data_removed': not data.exists(),
                    'cache_removed': not cache.exists(), 'executed_during_discovery': sentinel.exists(),
                    'neighbor_preserved': neighbor.read_bytes() == b'preserve unrelated app folder content\n'}
    finally:
        with _panel.step('Delete the remaining fixture files'):
            for path in reversed(owned):
                if path.exists():
                    shutil.rmtree(path)
            for path in reversed(created_parents):
                if path.exists():
                    try:
                        path.rmdir()
                    except OSError:
                        pass  # Preserve a parent another actor has populated.


def scenario(request):
    return app_remove(_panel.Panel(request.get('port', 8899)))


if __name__ == '__main__':
    raise SystemExit(_panel.serve(sys.argv[1:], scenario, ('port',)))
