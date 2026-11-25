#!/usr/bin/env python3
"""Observe Kodi in the TV Media Box profile, stop its service and start it again (stdlib only)."""
from pathlib import Path
import subprocess
import sys
import time

import _panel


KODI_UNIT = 'kodi.service'


def kodi_running():
    """Kodi's own binary; the kodi and kodi-standalone wrappers around it do not count."""
    return subprocess.run(['pgrep', '-x', 'kodi.bin'], capture_output=True, timeout=3).returncode == 0


def kodi_unit():
    return subprocess.run(['systemctl', 'is-active', KODI_UNIT],
                          capture_output=True, text=True, timeout=5).stdout.strip()


def kodi_samples(seconds, needed=3):
    """Consecutive one-second samples of a live Kodi under an active unit; an empty list on timeout."""
    deadline = time.monotonic() + seconds
    samples = []
    while time.monotonic() < deadline and len(samples) < needed:
        unit = kodi_unit()
        if unit == 'active' and kodi_running():
            samples.append({'unit': unit, 'kodi_running': True})
        else:
            samples.clear()
        time.sleep(1)
    return samples if len(samples) == needed else []


def mediabox():
    """Kodi as the TV Media Box profile ships it: a boot-time service on the main display.

    A started unit is not playback and not even a window, so the process is watched
    on its own, and the service is left running as it was found.
    """
    with _panel.step('Verify the booted profile is TV Media Box and its main display is connected'):
        origin = next((line.partition('=')[2] for line in Path('/etc/profile_origin').read_text().splitlines()
                       if line.startswith('origin_stock_name=')), '')
        if not origin.startswith('@TV-Media-Box_'):
            raise RuntimeError('MediaBox scenario must run in the TV Media Box profile, not in ' + (origin or 'an unknown one'))
        # The same connectors the profile's kodi-display-gate waits for before it starts Kodi.
        displays = sorted(path.parent.name for pattern in ('card*-HDMI-A-1/status', 'card*-DP-1/status')
                          for path in Path('/sys/class/drm').glob(pattern)
                          if path.read_text().strip() == 'connected')
        if not displays:
            raise RuntimeError('MediaBox scenario requires a connected HDMI or DP display')
    with _panel.step('Observe Kodi running under ' + KODI_UNIT + ' in three consecutive samples'):
        started = kodi_samples(60)
        if not started:
            raise RuntimeError('Kodi did not stay alive after the TV Media Box profile booted: '
                               + KODI_UNIT + ' is ' + (kodi_unit() or 'unknown'))
    stopped = restarted = None
    pending = None

    def cleanup():
        nonlocal restarted
        with _panel.step('Start ' + KODI_UNIT + ' again and observe Kodi running'):
            subprocess.run(['systemctl', 'start', '--no-block', KODI_UNIT], capture_output=True, timeout=10)
            restarted = kodi_samples(45)
            if not restarted:
                raise RuntimeError('Kodi did not come back after ' + KODI_UNIT + ' was started again')

    try:
        with _panel.step('Stop ' + KODI_UNIT + ' and wait for Kodi to exit'):
            # The unit's own stop asks Kodi to quit and gives it five seconds before killing it.
            subprocess.run(['systemctl', 'stop', KODI_UNIT], capture_output=True, timeout=30)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                stopped = {'unit': kodi_unit(), 'kodi_running': kodi_running()}
                if stopped['unit'] in ('inactive', 'failed') and not stopped['kodi_running']:
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError('Stopping ' + KODI_UNIT + ' left Kodi running')
    except Exception as error:
        pending = error
        raise
    finally:
        _panel.finish_cleanup(pending, cleanup)
    return {'profile_origin': origin, 'displays': displays, 'alive_samples': started,
            'stopped': stopped, 'restarted_samples': restarted}


def scenario(request):
    return mediabox()


if __name__ == '__main__':
    raise SystemExit(_panel.serve(sys.argv[1:], scenario, ()))
