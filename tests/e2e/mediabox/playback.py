"""Playback actions and picture readiness chosen by the HDMI product test."""
from pathlib import Path
import time

from fone_testing.platforms.linux.helpers import LinuxHelper
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT


class KodiPlayback:
    def __init__(self, helper: LinuxHelper, reporting):
        self.helper = helper
        self.reporting = reporting

    def step(self, title):
        return self.reporting.step(title)

    def kodi(self, action):
        reply = self.helper.run(Path(__file__).with_name('playback_agent.py'), {'action': action},
            support_files=(LINUX_REMOTE_ROOT / 'kodi_rpc.py',),
            label='mediabox-kodi-' + action, seconds=30, timeout=35, reserve=45, kill_after=5)
        with self.step('Verify the Kodi action completed: ' + action):
            assert reply['exit_code'] == 0, reply
        return reply


def wait_for_picture(analyzer):
    deadline = time.monotonic() + 18
    picture = None
    while time.monotonic() < deadline:
        picture = analyzer.picture()
        if picture['signal'] and picture['timing'].startswith('<1920x1080.p.60Hz.') and picture['crc'] > 0:
            break
        time.sleep(.7)
    return picture
