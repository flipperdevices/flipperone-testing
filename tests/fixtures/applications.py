"""The application tests choose actions; this fixture supplies their bounded runner."""
from fone_testing.sdk import Dut, Profile
from pathlib import Path

import pytest

from fone_testing.runtime.paths import LINUX_REMOTE_ROOT


@pytest.fixture
def run_application(dut: Dut):
    def run(action, port=8899):
        request = {'action': action, 'port': port}
        if action == 'mediabox':
            request['media_profile'] = Profile.MEDIA_BOX
        return dut.linux.helpers.run(
            Path(__file__).parents[1] / 'flipctl/agent.py', request,
            support_files=(LINUX_REMOTE_ROOT / 'flipctl.py',),
            label='application-' + action, seconds=180, timeout=220, reserve=260, kill_after=30,
        )
    return run
