"""Register adapters; the selected profile supplies collection data only."""
import pytest
from tests.profiles.qualification import (
    LINUX_QUALIFICATION, MCU_QUALIFICATION, MCU_SYSTEM, MCU_UNITS, QUALIFICATION,
    MCU_QUALIFICATION_SECONDS, QUALIFICATION_SECONDS,
)
from tests.linux.workloads.workload_parameters import WORKLOAD_PARAMETERS
from fone_testing.runtime.workload import workload_profile_id

pytest_plugins = (
    "fone_testing.pytest_plugin.reporting",
    "fone_testing.pytest_plugin.fixtures",
    "fone_testing.pytest_plugin.profile",
    "fone_testing.pytest_plugin.qualification",
)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if config.getoption('--nightly-prepared-dir') and config.getoption('--fone-profile') != 'qualification-mcu-units':
        raise pytest.UsageError('--nightly-prepared-dir is only supported by the MCU units profile')
    profiles = {
        'qualification': QUALIFICATION,
        'qualification-linux': LINUX_QUALIFICATION,
        'qualification-mcu': MCU_QUALIFICATION,
        'qualification-mcu-system': MCU_SYSTEM,
        'qualification-mcu-units': MCU_UNITS,
    }
    config._fone_profile = profiles.get(config.getoption('--fone-profile'))
    if config._fone_profile is not None and config.getoption('--nightly-timeout-seconds') is None:
        config.option.nightly_timeout_seconds = (QUALIFICATION_SECONDS
            if config.getoption('--fone-profile') in ('qualification', 'qualification-linux')
            else MCU_QUALIFICATION_SECONDS)
    config._fone_workload_parameters = None
    if config.getoption('--fone-profile') in ('qualification', 'qualification-linux'):
        identity = workload_profile_id(WORKLOAD_PARAMETERS)
        if config.getoption('--fone-workload-profile') not in ('default', identity):
            raise pytest.UsageError('--fone-workload-profile disagrees with the selected workload parameters')
        config._fone_workload_parameters = WORKLOAD_PARAMETERS
        config.option.fone_workload_profile = identity
