"""Frozen: the fake network tools a Wi-Fi device file meets (see the package docstring)."""
import json
from pathlib import Path
import sys


TOOL_PRELUDE = r'''import json
import os
from pathlib import Path
import sys

ROOT = Path(ROOT_TEXT)


def record(entry):
    with (ROOT / 'calls.jsonl').open('a') as stream:
        stream.write(json.dumps(entry) + '\n')


with (ROOT / 'pids.txt').open('a') as stream:
    stream.write(str(os.getpid()) + '\n')
argv = [Path(sys.argv[0]).name, *sys.argv[1:]]
'''

NMCLI = r'''
if argv[1:2] == ['--wait']:
    argv = [argv[0], *argv[3:]]
record(argv)
state_path = ROOT / 'nmcli-state.json'
state = json.loads(state_path.read_text())
call = argv[1:]
device = state['device']


def save():
    state_path.write_text(json.dumps(state))


def keyfile(text):
    """uuid, ssid bytes and bssid of a NetworkManager keyfile."""
    values = {}
    for line in text.splitlines():
        key, separator, value = line.partition('=')
        if separator:
            values.setdefault(key, value)
    ssid = bytes(int(part) for part in values['ssid'].split(';') if part)
    return values['uuid'], ssid.hex(), values['bssid']


if call[:2] == ['connection', 'load']:
    text = Path(call[2]).read_text()
    if state['canary'] and state['canary'] in text:
        record({'event': 'psk-seen', 'call': argv})
if state['fail'] and call[:2] == state['fail'].split():
    # A real nmcli can echo what it was given; the canary is printed bare on purpose.
    print('Error: ' + state['canary'])
    print('Error: ' + state['canary'], file=sys.stderr)
    record({'event': 'canary-printed', 'streams': ['stdout', 'stderr'], 'call': argv})
    raise SystemExit(4)
if call == ['-t', '-f', 'DEVICE,TYPE', 'device']:
    print(device + ':wifi')
elif call == ['-g', 'GENERAL.NM-MANAGED', 'device', 'show', device]:
    print('yes')
elif call == ['radio', 'wifi']:
    print(state['radio'])
elif call[:2] == ['radio', 'wifi'] and call[2:] in (['on'], ['off']):
    state['radio'] = 'enabled' if call[2] == 'on' else 'disabled'
    save()
elif call == ['-g', 'GENERAL.CON-UUID', 'device', 'show', device]:
    print(state['active'])
elif call == ['-g', 'GENERAL.AUTOCONNECT', 'device', 'show', device]:
    print(state['autoconnect'])
elif call[:4] == ['device', 'set', device, 'autoconnect'] and len(call) == 5:
    state['autoconnect'] = call[4]
    save()
elif call[:2] == ['connection', 'load'] and len(call) == 3:
    uuid, ssid, bssid = keyfile(text)
    state['profiles'][uuid] = {'ssid': ssid, 'bssid': bssid}
    save()
elif call[:3] == ['device', 'wifi', 'rescan']:
    pass
elif call[:9] == ['-t', '--escape', 'no', '-f', 'SSID-HEX,BSSID,CHAN', 'device', 'wifi', 'list', 'ifname']:
    for profile in state['profiles'].values():
        print(profile['ssid'] + ':' + profile['bssid'] + ':6')
elif call[:3] == ['connection', 'up', 'uuid'] and call[4:] == ['ifname', device]:
    state['active'] = call[3]
    save()
elif call == ['-g', 'UUID', 'connection', 'show']:
    known = [*state['loaded'], *state['profiles']]
    if state['previous'] != '--':
        known.append(state['previous'])
    print('\n'.join(known))
elif call[:3] == ['connection', 'delete', 'uuid'] and len(call) == 4:
    state['loaded'] = [uuid for uuid in state['loaded'] if uuid != call[3]]
    state['profiles'].pop(call[3], None)
    if state['active'] == call[3]:
        state['active'] = '--'
    save()
elif call == ['device', 'disconnect', device]:
    state['active'] = '--'
    save()
elif call == ['-g', 'GENERAL.STATE,GENERAL.REASON', 'device', 'show', device]:
    print('30 (disconnected)')
    print('0 (No reason given)')
else:
    print('unexpected nmcli call', file=sys.stderr)
    raise SystemExit(10)
'''

IP = r'''
record(argv)
if argv[1:] == ['-j', '-4', 'route', 'show', 'default']:
    print('[]')
elif argv[1:] == ['-j', '-4', 'address', 'show', 'dev', 'wlan0']:
    print('[{"addr_info":[{"local":"172.31.250.10"}]}]')
else:
    print('unexpected ip call', file=sys.stderr)
    raise SystemExit(10)
'''

SUCCEED = r'''
record(argv)
'''

# A transient timer: parses the options (``--opt=value``, ``--opt value``, ``--``), records the
# command it was asked to run later in <root>/armed/<n>/armed.json
# ({"command": [...], "files": {"<index>": "<snapshot name>"}}) and snapshots every file that
# command names, because the scenario removes them again when it ends normally.
SYSTEMD_RUN = r'''
record(argv)
# The systemd-run options that take a value; in the two-argument form the value is the next word.
VALUE_OPTIONS = {'-u', '--unit', '-p', '--property', '--timer-property', '--path-property', '--socket-property',
                 '--on-active', '--on-boot', '--on-startup', '--on-unit-active', '--on-unit-inactive',
                 '--on-calendar', '--description', '--slice', '-E', '--setenv', '--uid', '--gid', '--nice',
                 '--working-directory', '-M', '--machine', '-H', '--host', '--service-type'}
words, index = argv[1:], 0
while index < len(words):
    word = words[index]
    if word == '--':
        index += 1
        break
    if not word.startswith('-') or word == '-':
        break
    index += 2 if word in VALUE_OPTIONS else 1
command = words[index:]
armed_root = ROOT / 'armed'
armed_root.mkdir(exist_ok=True)
armed = armed_root / str(len(list(armed_root.iterdir())) + 1)
armed.mkdir()
files = {}
for index, value in enumerate(command):
    if os.path.isfile(value):
        snapshot = armed / (str(index) + '-' + Path(value).name)
        snapshot.write_bytes(Path(value).read_bytes())
        files[str(index)] = snapshot.name
(armed / 'armed.json').write_text(json.dumps({'command': command, 'files': files}))
'''

NETWORK_TOOLS = {'nmcli': NMCLI, 'ip': IP, 'systemd-run': SYSTEMD_RUN, 'systemctl': SUCCEED, 'ping': SUCCEED}


def write_network_tools(directory, fake_root, config):
    """Write the fake network tools into ``directory``, their state into the fake root; return the directory."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    root = Path(getattr(fake_root, 'root', fake_root)).resolve()
    config = {'device': 'wlan0', 'previous': '--', 'radio': 'enabled', 'autoconnect': 'yes', 'fail': None,
              'canary': None, 'loaded': [], **config}
    state = {**config, 'active': config['previous'], 'profiles': {}}
    (root / 'nmcli-state.json').write_text(json.dumps(state))
    for name, body in NETWORK_TOOLS.items():
        tool = directory / name
        tool.write_text('#!' + sys.executable + '\nROOT_TEXT = ' + repr(str(root)) + '\n' + TOOL_PRELUDE + body)
        tool.chmod(0o755)
    return directory
