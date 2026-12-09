"""Fixtures for the selected firmware pair and its preparation."""
import pytest
from fone_testing.runtime.errors import require_available
from tests.preparation.candidate import CandidatePreparation
from tests.preparation.receipts import assert_mcu_installation
from tests.linux.firmware.assertions import assert_linux_identity
from tests.mcu.assertions import assert_mcu_identity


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
