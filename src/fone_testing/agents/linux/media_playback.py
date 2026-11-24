"""Control the shipped Kodi session locally on the booted MediaBox."""
import codecs
import json
from pathlib import Path
import socket
import subprocess
import sys
import time


CLIP = '/var/lib/fone-mediabox-smoke/smoke.mp4'


def rpc(method, **params):
    request = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}
    decoder = json.JSONDecoder()
    utf8 = codecs.getincrementaldecoder('utf-8')()
    buffer = ''
    with socket.create_connection(('127.0.0.1', 9090), timeout=3) as connection:
        connection.sendall((json.dumps(request) + '\n').encode())
        while chunk := connection.recv(8192):
            buffer += utf8.decode(chunk)
            while buffer.strip():
                buffer = buffer.lstrip()
                try:
                    reply, end = decoder.raw_decode(buffer)
                except ValueError:
                    break
                buffer = buffer[end:]
                if reply.get('id') == 1:
                    if 'error' in reply:
                        raise RuntimeError(f'{method}: {reply["error"]}')
                    return reply['result']
    raise RuntimeError(f'{method}: Kodi closed JSON-RPC')


def player():
    for active in rpc('Player.GetActivePlayers'):
        pid = active['playerid']
        if active['type'] == 'video' and rpc('Player.GetItem', playerid=pid, properties=['file'])['item']['file'] == CLIP:
            return pid
    return None


def playback_state(pid):
    value = rpc('Player.GetProperties', playerid=pid, properties=['time', 'speed', 'currentvideostream'])
    t = value['time']
    position = t['hours'] * 3600 + t['minutes'] * 60 + t['seconds'] + t['milliseconds'] / 1000
    return {'position': position, 'speed': value['speed'], 'video': value['currentvideostream']}


def menu():
    deadline = time.monotonic() + 20
    observed = None
    while time.monotonic() < deadline:
        try:
            observed = rpc('GUI.GetProperties', properties=['currentwindow'])['currentwindow']
            if observed['id'] == 10000 and not rpc('Player.GetActivePlayers'):
                return observed
        except OSError:
            pass  # Kodi has not opened its loopback listener yet.
        time.sleep(.5)
    raise RuntimeError(f'Kodi Home did not appear: {observed!r}')


def exercise(action):
    if action == 'menu':
        subprocess.run(['systemctl', 'is-active', '--quiet', 'kodi.service'], check=True, timeout=5)
        return {'window': menu()}
    if action == 'play':
        if rpc('Player.GetActivePlayers') or not Path(CLIP).is_file():
            raise RuntimeError('Expected an idle Kodi and the isolated smoke clip')
        rpc('Player.Open', item={'file': CLIP}, options={'resume': False})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            pid = player()
            if pid is not None:
                value = playback_state(pid)
                if value['speed'] == 1 and value['position'] > .1:
                    return value
            time.sleep(.3)
        raise RuntimeError('The smoke clip did not start')
    pid = player()
    if action == 'stop':
        if pid is not None:
            rpc('Player.Stop', playerid=pid)
        return {'window': menu()}
    if pid is None:
        raise RuntimeError('The smoke clip is no longer playing')
    if action in ('pause', 'resume'):
        rpc('Player.PlayPause', playerid=pid, play=action == 'resume')
    elif action != 'state':
        raise ValueError(f'Unknown MediaBox action: {action}')
    return playback_state(pid)


if __name__ == '__main__':
    print(json.dumps(exercise(sys.argv[1])))
