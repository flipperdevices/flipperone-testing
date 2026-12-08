"""Explicit preparation and resource factories for product scenarios."""
from fone_testing.sdk import Dut, Lab
import tempfile
import pytest

from fone_testing.runtime.errors import require_available
from tests.product.firmware.preparation_client import CandidatePreparation
from tests.product.firmware.assertions import assert_linux_identity, assert_mcu_identity, assert_mcu_installation
from tests.product.profiles.session import profile_scenario
from tests.product.profiles.update_session import user_update_scenario


def verify_candidate_pair(suite, label, reporting):
    require_available(suite.resources)
    assert_linux_identity(suite.dut.linux.identity(label), suite.expected, reporting)
    uid = suite.initial.get('report', {}).get('versions', {}).get('mcu', {}).get('rp2350_hardware_uid')
    assert_mcu_identity(suite.dut.mcu.identity(label), suite.candidate['mcu']['expect'], uid, reporting)


@pytest.fixture
def verified_candidate_pair(suite, reporting, checkpoint):
    def verify(label=checkpoint):
        verify_candidate_pair(suite, label, reporting)
    return verify


@pytest.fixture
def verify_selected_candidate(suite, verified_candidate_pair, request):
    """Explicit guard for runs with a selected qualification candidate."""
    def verify():
        if getattr(suite, 'profile', None):
            verified_candidate_pair('functional-' + request.node.originalname)
    return verify


@pytest.fixture
def candidate_preparation(suite) -> CandidatePreparation:
    return CandidatePreparation(suite)


@pytest.fixture
def mcu_units_preparation(suite, pytestconfig, reporting):
    def prepare():
        if getattr(suite, 'profile', None) != 'qualification-mcu-units':
            return
        prepared_dir = pytestconfig.getoption('--nightly-prepared-dir')
        preparation = CandidatePreparation(suite)
        if prepared_dir:
            preparation.reuse_preparation(prepared_dir)
        else:
            preparation.install_candidate()
            assert_mcu_installation(suite.candidate, preparation.mcu_installation(), reporting)
        verify_candidate_pair(suite, 'mcu-units-start', reporting)
    return prepare


@pytest.fixture
def profile_session(suite, lab: Lab):
    def open_profile(kind, *, media_smoke=False):
        return profile_scenario(suite.resources, kind, lab=lab, media_smoke=media_smoke)
    return open_profile


@pytest.fixture
def user_update_session(suite, lab: Lab):
    def open_update(source_build, target_build):
        return user_update_scenario(suite.resources, source_build, target_build, lab=lab,
                                    local=bool(getattr(suite.args, 'dut_host', None)))
    return open_update


@pytest.fixture
def ensure_router_profile(dut: Dut, expected_linux_identity, reporting):
    def ensure():
        if any(row['name'] == '@Router' for row in dut.linux.profiles.snapshot()['profiles']):
            return
        from fone_testing.infrastructure.builds.profile_stock import profile_stock_pack
        from fone_testing.infrastructure.builds.candidates import download_archive
        build = expected_linux_identity['BUILD_ID']
        pack = profile_stock_pack('Router', build)
        with tempfile.TemporaryDirectory() as directory:
            archive = download_archive({**pack, 'size_bytes': pack['size']}, directory)
            reply = dut.linux.profiles.install_router(build, pack, archive)
        with reporting.step('Verify the Router stock was installed for the selected Linux build'):
            assert reply['exit_code'] == 0 and reply.get('status') == 'passed', reply
    return ensure
