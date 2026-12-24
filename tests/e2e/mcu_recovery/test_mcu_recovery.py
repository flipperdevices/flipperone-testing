"""Explicit recovery of an f2 MCU and update from Linux after recovery."""
from pathlib import Path
import re

import allure
import pytest

from fone_testing.sdk import DeviceResources, Dut, Lab
from tests.e2e.mcu_recovery.session import McuRecovery
from tests.mcu.assertions import assert_mcu_identity

pytestmark = [
    pytest.mark.fone_platform('mcu'),
    pytest.mark.mcu_recovery,
    pytest.mark.fone_requires_option('--mcu-recovery-manifest'),
]

BOOT_HEADERS = [('0x10002000', 4096), ('0x10782000', 4096)]


@pytest.fixture
def recovery(environment: DeviceResources, lab: Lab, pytestconfig) -> McuRecovery:
    return McuRecovery(environment, lab, Path(pytestconfig.getoption('--mcu-recovery-manifest')))


def verify_baseline(baseline):
    assert re.fullmatch('[0-9a-f]{16}', baseline['identity']['rp2350_hardware_uid'])
    assert re.fullmatch('[0-9a-f]{64}', baseline['flash_sha256'])
    assert baseline['boot']['slot'] in ('A', 'B')
    assert baseline['data']['bytes'] == 1028096
    assert re.fullmatch('[0-9a-f]{64}', baseline['data']['sha256'])


def verify_boot(boot, slot, baseline, recovery, *, committed=False):
    assert boot['slot'] == slot
    assert boot['commit'] is committed
    assert_mcu_identity(boot['identity'], recovery.selected['expect'], baseline['identity']['rp2350_hardware_uid'])


def verify_services(dut, baseline, recovery, checkpoint):
    identity = dut.mcu.identity(checkpoint)
    assert_mcu_identity(identity, recovery.selected['expect'], baseline['identity']['rp2350_hardware_uid'])
    assert {'cpu_app_start', 'cpu_app_maskrom'} <= dut.mcu.apps(checkpoint).keys()
    assert dut.mcu.power_status(checkpoint)['BAT.voltage']


def install_recovery(recovery, baseline, reporting):
    with reporting.step('Install the single recovery UF2 and verify the A startup'):
        loaded = recovery.install()
        assert loaded['verified'] is True
        assert loaded['sha256'] == recovery.files['recovery']['sha256']
        assert loaded['data'] == baseline['data']
        verify_boot(loaded['boot'], 'A', baseline, recovery)


def check_recovery(dut, recovery, reporting, *, fault=None):
    with recovery.cycle() as baseline:
        verify_baseline(baseline)
        if fault:
            with reporting.step('Erase boot metadata and verify the fault in BOOTSEL'):
                observed = recovery.lab.mcu_recovery('invalidate', scenario=fault)
                table = [('0x10000000', 8192)] if fault == 'invalid-pt' else []
                assert [(part['address'], part['bytes']) for part in observed['erased']] == table + BOOT_HEADERS
                assert all(part['verified'] is True for part in observed['erased'])
                assert observed['partition_table_present'] is (fault == 'invalid-ab')
                assert observed['uid'] == baseline['identity']['rp2350_hardware_uid']
                assert observed['boot_type'] == 'bootsel'

        install_recovery(recovery, baseline, reporting)
        with reporting.step('Verify the recovered MCU CLI and normal services'):
            verify_services(dut, baseline, recovery, 'recovered')

        with reporting.step('Reboot normally and verify MCU A still works'):
            rebooted = recovery.lab.mcu_recovery('reboot')
            assert rebooted['cpu_off'] is True
            verify_boot(rebooted['boot'], 'A', baseline, recovery)
            assert_mcu_identity(dut.mcu.identity('rebooted'), recovery.selected['expect'],
                                baseline['identity']['rp2350_hardware_uid'])

        with reporting.step('Verify recovery bytes, partition table and Data before cleanup'):
            digest = recovery.files['recovery']['sha256']
            flash = recovery.lab.mcu_recovery('inspect-recovery', sha256=digest)
            assert flash['a_matches'] is True and flash['a_tbyb'] is False
            assert flash['sha256'] == digest
            assert flash['partition_table_sha256'] == baseline['partition_table_sha256']
            assert flash['data'] == baseline['data']
            verify_boot(flash['boot'], 'A', baseline, recovery)


def verify_updater(value, states, reset_mode):
    assert value['state'] in states and value['error'] == 0, value
    # The upper byte of BOOT_STATUS is the boot type.
    assert value['boot_status'] & 0xff == ord('A'), value
    assert value['reset_mode'] == reset_mode, value


@allure.epic('Boot & Profiles')
@allure.feature('MCU firmware recovery')
@pytest.mark.fone_metadata(
    component='Firmware', suite='Recovery', test_type='Functional', level='E2E',
    intent='Hybrid', primary_system='MCU Firmware', systems=('MCU Firmware', 'Storage'),
    interfaces=('SWD', 'USB', 'UART'), release_lanes=('Nightly', 'RC', 'Regression'), criticality='Core',
)
class TestMcuRecovery:
    @allure.title('Install one recovery UF2 and continue using MCU A')
    @pytest.mark.fone_identity('mcu.recovery.healthy')
    def test_healthy_recovery(self, dut: Dut, recovery, reporting):
        check_recovery(dut, recovery, reporting)

    @allure.title('Recover a working MCU after both A/B boot headers are erased')
    @pytest.mark.fone_identity('mcu.recovery.invalid-ab')
    def test_recovery_with_invalid_ab(self, dut: Dut, recovery, reporting):
        check_recovery(dut, recovery, reporting, fault='invalid-ab')

    @allure.title('Recover a working MCU without an existing partition table or bootable A/B')
    @pytest.mark.fone_identity('mcu.recovery.invalid-pt')
    def test_recovery_without_partition_table(self, dut: Dut, recovery, reporting):
        check_recovery(dut, recovery, reporting, fault='invalid-pt')

    @allure.title('Retry an interrupted I2C update and continue using committed MCU B')
    @pytest.mark.fone_identity('mcu.recovery.interrupted-i2c')
    @pytest.mark.fone_metadata(
        systems=('MCU Firmware', 'CPU Linux', 'Storage'), interfaces=('SWD', 'USB', 'UART', 'I2C', 'SSH'),
    )
    def test_interrupted_i2c_update(self, dut: Dut, recovery, reporting):
        with recovery.cycle() as baseline:
            verify_baseline(baseline)
            install_recovery(recovery, baseline, reporting)
            with reporting.step('Boot the selected Linux entry without changing the persistent default'):
                selection = recovery.lab.mcu_recovery('linux')
                assert selection['automatic'] is True
                assert selection['persistent_default_changed'] is False
                assert selection['selection'] == 'uboot-bootflow'

            with recovery.i2c_inputs(dut.linux) as directory:
                with reporting.step('Verify the I2C updater is idle while MCU A runs'):
                    verify_updater(recovery.updater('status', directory), (0,), reset_mode=0)

                with reporting.step('Interrupt the sender after 128 blocks and verify A remains active'):
                    interrupted = recovery.updater('interrupt', directory)
                    assert interrupted['exit_code'] == 86 and interrupted['blocks'] == 128
                    assert 'State: DONE' not in interrupted['log']
                    verify_updater(interrupted['after'], (1, 2), reset_mode=0)

                with reporting.step('Retry the update, abort the previous attempt and reach DONE'):
                    updated = recovery.updater('update', directory)
                    verify_updater(updated['before'], (1, 2), reset_mode=0)
                    assert type(updated['exit_code']) is int and updated['exit_code'] == 0
                    assert updated['aborted_previous'] is True and updated['done'] is True
                    verify_updater(updated['after'], (3,), reset_mode=1)

            with reporting.step('Power Linux off and verify the automatic commit and startup of MCU B'):
                committed = recovery.lab.mcu_recovery('commit')
                recovery.resources.network = None
                assert committed['trigger'] == 'linux-poweroff' and committed['cpu_off'] is True
                verify_boot(committed['boot'], 'B', baseline, recovery, committed=True)

            with reporting.step('Reboot normally and verify MCU B works without another commit'):
                rebooted = recovery.lab.mcu_recovery('reboot')
                assert rebooted['cpu_off'] is True
                verify_boot(rebooted['boot'], 'B', baseline, recovery)
                verify_services(dut, baseline, recovery, 'updated')

            with reporting.step('Verify committed B bytes, cleared TBYB, invalidated A, partition table and Data'):
                flash = recovery.inspect_update()
                assert flash['normal_sha256'] == recovery.files['normal']['sha256']
                assert re.fullmatch('[0-9a-f]{64}', flash['expected_b_sha256'])
                assert flash['observed_b_sha256'] == flash['expected_b_sha256']
                assert flash['b_matches'] is True and flash['b_tbyb'] is False
                assert flash['a_header_erased'] is True
                assert flash['partition_table_sha256'] == baseline['partition_table_sha256']
                assert flash['data'] == baseline['data']
                verify_boot(flash['boot'], 'B', baseline, recovery)
