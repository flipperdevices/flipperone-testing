"""Linux initialization tests for firmware."""
import allure
import pytest
from tests.linux.assertions import require, require_i2c
from tests.linux import board_expectations as board
from tests import known_issues


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]
TYPEC_FUNCTION = 'flipper-one-typec'


class UcsiDriverMissing(AssertionError):
    """The Type-C cell exists but has no bound driver."""


@allure.epic('Boot & Profiles')
@allure.feature('Linux MCU driver initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='MCU',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'MCU Firmware'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='Core',
)
@pytest.mark.usefixtures('engineering_board')
class TestFirmwareInitialization:
    @allure.title('Verify the Linux MCU driver is initialized')
    @pytest.mark.fone_identity('cb1dd006f7f42c05785ed006d424a511', testops_id=14929,
        legacy_full_name='tests.product.firmware.test_initialization.TestFirmwareInitialization#test_mcu_initialized')
    def test_mcu_initialized(self, devices, reporting):
        require_i2c(devices, 'flipper,one-mcu', 'flipper-one-mcu', reporting=reporting)

    @pytest.mark.parametrize('name,expected_driver', [
        pytest.param(
            name, expected_driver, id=name.removeprefix('flipper-one-'),
            marks=known_issues.marks(known_issues.UCSI_NOT_EXPOSED, raises=UcsiDriverMissing)
            if name == TYPEC_FUNCTION else (),
        )
        for name, expected_driver in board.MCU_FUNCTION_DRIVERS])
    @allure.title('MCU function initialization: {name}')
    @pytest.mark.fone_identity('0ef1467717b73b572b963856525cb9e0', testops_id=15184,
        legacy_full_name='tests.product.firmware.test_initialization.TestFirmwareInitialization#test_mcu_function_initialized')
    def test_mcu_function_initialized(self, devices, name, expected_driver, reporting):
        function = require(devices['mcu_functions'], f'MCU function {name}', name=name, reporting=reporting)
        with reporting.step(f'Verify {name} is bound to the {expected_driver} driver'):
            driver = function['driver']
            if name == TYPEC_FUNCTION and driver is None:
                raise UcsiDriverMissing(f'{name} has no bound driver: {function}')
            assert driver == expected_driver, f'{name} is not bound to {expected_driver}: {function}'

    @allure.title('Verify the MCU registers the remaining MFD cells')
    @pytest.mark.fone_identity('00f1b928196b12c3c3e0d7e024bb3bae', testops_id=15270,
        legacy_full_name='tests.product.firmware.test_initialization.TestFirmwareInitialization#test_mcu_cells_registered')
    def test_mcu_cells_registered(self, devices, reporting):
        functions = devices['mcu_functions']
        with reporting.step('Verify the MCU registers the power, regulators and thermal MFD cells'):
            reporting.attach_json('MCU MFD cells', functions)
            missing = set(board.MCU_REGISTERED_FUNCTIONS) - {function['name'] for function in functions}
            assert not missing, f'MCU MFD cells not registered: {sorted(missing)}'
