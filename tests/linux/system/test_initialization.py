"""Linux initialization tests for USB."""
import allure
import pytest
from tests.linux.assertions import require, require_number
from tests.linux import board_expectations as board


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Platform')
@allure.feature('USB and Type-C initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='USB',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='High',
)
@pytest.mark.usefixtures('engineering_board')
class TestUsbInitialization:
    @pytest.mark.parametrize('name,usb_id,expected_driver,speed', board.ONBOARD_USB_LINKS,
                             ids=['usb2-hub', 'usb3-hub', 'wireless-module'])
    @allure.title('On-board USB device link: {name} {usb_id}')
    @pytest.mark.fone_identity('5c954784e550f9246e187ff4cbf42175', testops_id=15191,
        legacy_full_name='tests.product.system.test_initialization.TestUsbInitialization#test_onboard_usb_device_link')
    def test_onboard_usb_device_link(self, devices, name, usb_id, expected_driver, speed, reporting):
        device = require(devices['usb'], f'on-board USB device {name}', name=name, usb_id=usb_id,
                         driver=expected_driver, reporting=reporting)
        with reporting.step(f'Verify {name} links at {speed} Mbit/s or faster'):
            observed_speed = require_number(device, 'speed')
            assert observed_speed >= speed, f'{name} links at {device["speed"]} Mbit/s, expected {speed}'

    @pytest.mark.parametrize('compatible,expected_driver', board.TYPEC_PORTS, ids=['fusb302', 'hd3ss3220'])
    @allure.title('Type-C port initialization: {compatible}')
    @pytest.mark.fone_identity('f7e92b116c318d52bb0b0a687bc13c7c', testops_id=15194,
        legacy_full_name='tests.product.system.test_initialization.TestUsbInitialization#test_typec_port_initialized')
    def test_typec_port_initialized(self, devices, compatible, expected_driver, reporting):
        ports = [port for port in devices['typec'] if compatible in port['compatible']]
        require(ports, f'{compatible} Type-C port', driver=expected_driver, reporting=reporting)
