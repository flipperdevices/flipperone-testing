"""Read-only Linux readiness and USB identity across the DUT and its host."""
import allure
import pytest

pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.device_baseline]


@allure.epic('Platform')
@allure.feature('Linux system readiness')
@allure.title('Verify the Linux service manager reports a running system')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Boot',
    suite='Runtime',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Smoke', 'Regression', 'Nightly'),
    criticality='Core',
)
@pytest.mark.fone_identity('c26bb836a7cefa43ed3c012d05efb74b', testops_id=16381,
    legacy_full_name='tests.product.system.test_baseline#test_linux_system_is_running')
def test_linux_system_is_running(devices, reporting):
    observed = devices['system_state']
    with reporting.step('Verify systemd reports the running system state'):
        reporting.attach_json('Linux system state', observed)
        assert observed.get('returncode') == 0 and observed.get('stdout') == 'running', observed


@allure.epic('Boot & Profiles')
@allure.feature('USB device enumeration')
@allure.title('Verify the host enumerates the running DUT USB identity')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='USB',
    suite='Connectivity',
    level='Integration',
    intent='Technical',
    primary_system='Flipper One Device',
    systems=('Flipper One Device', 'CPU Linux', 'Host PC'),
    interfaces=('USB', 'CLI'),
    release_lanes=('RC', 'Smoke', 'Regression', 'Nightly'),
    criticality='Core',
)
@pytest.mark.fone_identity('42a220a7d973377ada97e1c5bef960ef', testops_id=16378,
    legacy_full_name='tests.product.system.test_baseline#test_usb_identity_matches_host')
def test_usb_identity_matches_host(devices, host_usb_devices, reporting):
    with reporting.step('Verify the DUT exposes its Flipper One USB gadget with a serial number'):
        gadgets = [item for item in devices['usb_gadgets']
                   if str(item['vendor']).lower() == '0x37c1' and item.get('udc')]
        reporting.attach_json('DUT USB gadget identity', gadgets)
        identities = {(str(item['product']).lower().removeprefix('0x'), serial)
                      for item in gadgets for serial in item['serials'] if serial}
        assert identities, 'The DUT has no bound Flipper USB gadget with a serial number'
    with reporting.step('Verify the host enumerates a healthy USB device with the same serial number'):
        observed = [item for item in host_usb_devices if item.get('vendor') == '37c1'
                    and (item.get('product'), item['serial']) in identities]
        assert observed, 'Host USB enumeration does not contain the SSH-connected DUT'
        assert all(item['status'] == 'OK' for item in observed), observed
