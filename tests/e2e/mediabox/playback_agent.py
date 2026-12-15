"""Control the shipped Kodi session locally on the booted MediaBox."""
import json
from pathlib import Path
import subprocess
import sys
import time


if __package__:
    from fone_testing.platforms.linux.remote.kodi_rpc import rpc
else:
    from kodi_rpc import rpc


CLIP = '/var/lib/fone-mediabox-smoke/smoke.mp4'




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
    try:
        print(json.dumps(exercise(json.load(sys.stdin)['action'])))
    except Exception as error:
        print(json.dumps({'error': type(error).__name__ + ': ' + str(error)}))
        raise SystemExit(1)
