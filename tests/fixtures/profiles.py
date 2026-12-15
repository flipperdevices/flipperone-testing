"""Profile snapshots, helper execution and profile resources."""
from functools import partial
from pathlib import Path
import tempfile
import pytest
from fone_testing.sdk import Dut, Lab, Profile
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from tests.linux.profiles.session import profile_scenario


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
    return partial(dut.linux.helpers.run, Path(__file__).parents[1] / 'linux/profiles/agent.py',
                   label='profile-tools', mount_namespace=True, support_files=(LINUX_REMOTE_ROOT / 'profiles.py',))


@pytest.fixture
def profile_session(suite, lab: Lab):
    def open_profile(kind, *, media_smoke=False):
        return profile_scenario(suite.resources, kind, lab=lab, media_smoke=media_smoke)
    return open_profile


@pytest.fixture
def ensure_router_profile(dut: Dut, expected_linux_identity, reporting):
    def ensure():
        if any(Profile.ROUTER.matches(row['name'].removeprefix('@')) for row in dut.linux.profiles.snapshot()['profiles']):
            return
        from fone_testing.infrastructure.builds.profile_stock import profile_stock_pack
        from fone_testing.infrastructure.builds.candidates import download_archive
        build = expected_linux_identity['BUILD_ID']
        pack = profile_stock_pack(Profile.ROUTER, build)
        with tempfile.TemporaryDirectory() as directory:
            archive = download_archive({**pack, 'size_bytes': pack['size']}, directory)
            reply = dut.linux.profiles.install_router(build, pack, archive)
        with reporting.step('Verify the Router stock was installed for the selected Linux build'):
            assert reply['exit_code'] == 0 and reply.get('status') == 'passed', reply
    return ensure
