"""Resources and explicit artifact selection for product profile checks."""
from fone_testing.sdk import Dut
from functools import partial
import os
from pathlib import Path
import re

import pytest

from fone_testing.runtime.paths import LINUX_REMOTE_ROOT


@pytest.fixture
def product_profile_snapshot(dut: Dut):
    return dut.linux.profiles.snapshot()


@pytest.fixture
def expected_product_profile(suite, pytestconfig):
    expected = (suite.expected.get('profile') if getattr(suite, 'profile', None)
                else pytestconfig.getoption('--expected-product-profile'))
    if not expected:
        pytest.fail('Profile behavior requires an explicit --expected-product-profile')
    return expected


@pytest.fixture
def profile_helper(dut: Dut):
    return partial(dut.linux.helpers.run, Path(__file__).with_name('agent.py'),
                   label='profile-tools', mount_namespace=True, support_files=(LINUX_REMOTE_ROOT / 'profiles.py',))


def require_update_builds(source, target):
    builds = (target,) if source is None else (source, target)
    if any(not isinstance(build, str) or not re.fullmatch('[1-9][0-9]*', build) for build in builds):
        pytest.fail('Profile updates require positive numeric rootfs builds')
    if source is not None and int(source) >= int(target):
        pytest.fail('Profile updates require numeric source < target rootfs builds')


@pytest.fixture
def update_selection(suite, pytestconfig):
    source = (pytestconfig.getoption('--user-update-source-build')
              or os.getenv('FO_TEST_LINUX_UPDATE_SOURCE_BUILD') or None)
    target = pytestconfig.getoption('--user-update-target-build') or os.getenv('FO_TEST_LINUX_UPDATE_BUILD')
    candidate = getattr(suite, 'candidate', None)
    pinned = (getattr(suite, 'profile', None)
              or isinstance(candidate, dict) and isinstance(candidate.get('linux'), dict))
    if pinned:
        expected = getattr(suite, 'expected', None)
        selected = expected.get('BUILD_ID') if isinstance(expected, dict) else None
        if not selected:
            pytest.fail('Selected Linux candidate has no expected BUILD_ID for its update scenario')
        if target and target != selected:
            pytest.fail('User update must target the exact selected nightly/RC rootfs build')
        target = selected
    if not target:
        pytest.fail('Select the update target with --user-update-target-build or FO_TEST_LINUX_UPDATE_BUILD')
    require_update_builds(source, target)
    return source, target


@pytest.fixture
def linux_update_request(update_selection):
    source, target = update_selection
    return {'action': 'linux-update', 'build': target, 'source_build': source}


@pytest.fixture(scope='session')
def _release_sources():
    return {}


@pytest.fixture
def update_builds(update_selection, suite, reporting, _release_sources):
    source, target = update_selection
    if source is None and getattr(suite, 'profile', None):
        if target not in _release_sources:
            from fone_testing.infrastructure.builds.update_source import release_source
            with reporting.step('Pin the latest published release rootfs older than the selected candidate'):
                _release_sources[target] = release_source(target)
        provenance = _release_sources[target]
        reporting.attach_json('User update source provenance', provenance)
        source = provenance['source']
    if source is None:
        pytest.fail('Select the release source with --user-update-source-build or FO_TEST_LINUX_UPDATE_SOURCE_BUILD')
    require_update_builds(source, target)
    return source, target
