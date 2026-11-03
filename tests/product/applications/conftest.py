import pytest

from fone_testing.domains.applications.operations import Applications


@pytest.fixture
def applications(suite, dut):
    return Applications(suite)
