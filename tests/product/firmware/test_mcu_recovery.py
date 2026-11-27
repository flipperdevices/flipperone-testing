"""Three MCU recovery cases and one interrupted I2C update on a physical f2."""
import re

import allure
import pytest


pytestmark = [pytest.mark.fone_platform('mcu'), pytest.mark.mcu_recovery]


def assert_baseline(baseline):
    assert re.fullmatch('[0-9a-f]{16}', baseline['identity']['rp2350_hardware_uid'])
    assert re.fullmatch('[0-9a-f]{64}', baseline['flash_sha256'])
    assert baseline['data']['bytes'] == 1028096
    assert re.fullmatch('[0-9a-f]{64}', baseline['data']['sha256'])


def assert_boot(boot, slot, baseline, expected, *, committed=False):
    assert boot['slot'] == slot
    assert boot['commit'] is committed
    assert boot['identity']['rp2350_hardware_uid'] == baseline['identity']['rp2350_hardware_uid']
    assert all(boot['identity'].get(key) == value for key, value in expected.items())


@allure.epic('Boot & Profiles')
@allure.feature('MCU firmware recovery')
@pytest.mark.fone_metadata(
    component='Firmware', suite='Recovery', test_type='Functional', level='E2E',
    intent='Hybrid', primary_system='MCU Firmware', systems=('MCU Firmware', 'Storage'),
    interfaces=('SWD', 'USB', 'UART'), release_lanes=('RC', 'Nightly', 'Regression'), criticality='Core',
)
class TestMcuRecovery:
    @allure.title('Install one recovery UF2 and continue using MCU A')
    def test_healthy_recovery(self, request, dut, reporting):
        with dut.firmware.recovery(request.config.getoption('--mcu-recovery-manifest')) as recovery:
            with reporting.step('Back up the original MCU flash and Data'):
                baseline = recovery.backup()
                assert_baseline(baseline)

            with reporting.step('Install the single recovery UF2 and verify the A startup'):
                loaded = recovery.install()
                assert loaded['verified'] is True
                assert loaded['sha256'] == recovery.selected['files']['recovery']['sha256']
                assert loaded['data'] == baseline['data']
                assert_boot(loaded['boot'], 'A', baseline, recovery.selected['expect'])

            with reporting.step('Verify the recovered MCU CLI and normal services'):
                identity = recovery.identity()
                assert identity['rp2350_hardware_uid'] == baseline['identity']['rp2350_hardware_uid']
                assert {'cpu_app_start', 'cpu_app_maskrom'} <= dut.firmware.apps(checkpoint='recovered').keys()
                assert dut.power.status(checkpoint='recovered')['BAT.voltage']

            with reporting.step('Reboot normally and verify MCU A still works'):
                rebooted = recovery.reboot()
                assert rebooted['cpu_off'] is True
                assert_boot(rebooted['boot'], 'A', baseline, recovery.selected['expect'])
                assert recovery.identity()['rp2350_hardware_uid'] == identity['rp2350_hardware_uid']

            with reporting.step('Verify recovery bytes, partition table and Data before cleanup'):
                flash = recovery.inspect_recovery()
                assert flash['a_matches'] is True and flash['a_tbyb'] is False
                assert flash['sha256'] == recovery.selected['files']['recovery']['sha256']
                assert flash['partition_table_sha256'] == baseline['partition_table_sha256']
                assert flash['data'] == baseline['data']
                assert_boot(flash['boot'], 'A', baseline, recovery.selected['expect'])

    @allure.title('Recover a working MCU after both A/B boot headers are erased')
    def test_recovery_with_invalid_ab(self, request, dut, reporting):
        with dut.firmware.recovery(request.config.getoption('--mcu-recovery-manifest')) as recovery:
            with reporting.step('Back up the original MCU flash and Data'):
                baseline = recovery.backup()
                assert_baseline(baseline)

            with reporting.step('Erase both A/B boot headers and verify the fault in BOOTSEL'):
                fault = recovery.invalidate('invalid-ab')
                assert [(part['address'], part['bytes']) for part in fault['erased']] == [
                    ('0x10002000', 4096), ('0x10782000', 4096)]
                assert all(part['verified'] is True for part in fault['erased'])
                assert fault['partition_table_present'] is True
                assert fault['uid'] == baseline['identity']['rp2350_hardware_uid']
                assert fault['boot_type'] == 'bootsel'

            with reporting.step('Install the single recovery UF2 and verify the A startup'):
                loaded = recovery.install()
                assert loaded['verified'] is True
                assert loaded['sha256'] == recovery.selected['files']['recovery']['sha256']
                assert loaded['data'] == baseline['data']
                assert_boot(loaded['boot'], 'A', baseline, recovery.selected['expect'])

            with reporting.step('Verify the recovered MCU CLI and normal services'):
                identity = recovery.identity()
                assert identity['rp2350_hardware_uid'] == baseline['identity']['rp2350_hardware_uid']
                assert {'cpu_app_start', 'cpu_app_maskrom'} <= dut.firmware.apps(checkpoint='recovered').keys()
                assert dut.power.status(checkpoint='recovered')['BAT.voltage']

            with reporting.step('Reboot normally and verify MCU A still works'):
                rebooted = recovery.reboot()
                assert rebooted['cpu_off'] is True
                assert_boot(rebooted['boot'], 'A', baseline, recovery.selected['expect'])
                assert recovery.identity()['rp2350_hardware_uid'] == identity['rp2350_hardware_uid']

            with reporting.step('Verify recovery bytes, partition table and Data before cleanup'):
                flash = recovery.inspect_recovery()
                assert flash['a_matches'] is True and flash['a_tbyb'] is False
                assert flash['sha256'] == recovery.selected['files']['recovery']['sha256']
                assert flash['partition_table_sha256'] == baseline['partition_table_sha256']
                assert flash['data'] == baseline['data']
                assert_boot(flash['boot'], 'A', baseline, recovery.selected['expect'])

    @allure.title('Recover a working MCU without an existing partition table or bootable A/B')
    def test_recovery_without_partition_table(self, request, dut, reporting):
        with dut.firmware.recovery(request.config.getoption('--mcu-recovery-manifest')) as recovery:
            with reporting.step('Back up the original MCU flash and Data'):
                baseline = recovery.backup()
                assert_baseline(baseline)

            with reporting.step('Erase the whole table area and A/B boot headers; confirm no recognized partitions'):
                fault = recovery.invalidate('invalid-pt')
                assert [(part['address'], part['bytes']) for part in fault['erased']] == [
                    ('0x10000000', 8192), ('0x10002000', 4096), ('0x10782000', 4096)]
                assert all(part['verified'] is True for part in fault['erased'])
                assert fault['partition_table_present'] is False
                assert fault['uid'] == baseline['identity']['rp2350_hardware_uid']
                assert fault['boot_type'] == 'bootsel'

            with reporting.step('Restore the table and MCU A using only the recovery UF2'):
                loaded = recovery.install()
                assert loaded['verified'] is True
                assert loaded['sha256'] == recovery.selected['files']['recovery']['sha256']
                assert loaded['data'] == baseline['data']
                assert_boot(loaded['boot'], 'A', baseline, recovery.selected['expect'])

            with reporting.step('Verify the recovered MCU CLI and normal services'):
                identity = recovery.identity()
                assert identity['rp2350_hardware_uid'] == baseline['identity']['rp2350_hardware_uid']
                assert {'cpu_app_start', 'cpu_app_maskrom'} <= dut.firmware.apps(checkpoint='recovered').keys()
                assert dut.power.status(checkpoint='recovered')['BAT.voltage']

            with reporting.step('Reboot normally and verify MCU A still works'):
                rebooted = recovery.reboot()
                assert rebooted['cpu_off'] is True
                assert_boot(rebooted['boot'], 'A', baseline, recovery.selected['expect'])
                assert recovery.identity()['rp2350_hardware_uid'] == identity['rp2350_hardware_uid']

            with reporting.step('Verify recovery bytes, restored partition table and preserved Data before cleanup'):
                flash = recovery.inspect_recovery()
                assert flash['a_matches'] is True and flash['a_tbyb'] is False
                assert flash['sha256'] == recovery.selected['files']['recovery']['sha256']
                assert flash['partition_table_sha256'] == baseline['partition_table_sha256']
                assert flash['data'] == baseline['data']
                assert_boot(flash['boot'], 'A', baseline, recovery.selected['expect'])

    @allure.title('Retry an interrupted I2C update and continue using committed MCU B')
    @pytest.mark.fone_metadata(
        systems=('MCU Firmware', 'CPU Linux', 'Storage'), interfaces=('SWD', 'USB', 'UART', 'I2C', 'SSH'),
    )
    def test_interrupted_i2c_update(self, request, dut, reporting):
        with dut.firmware.recovery(request.config.getoption('--mcu-recovery-manifest')) as recovery:
            with reporting.step('Back up the original MCU flash and Data'):
                baseline = recovery.backup()
                assert_baseline(baseline)

            with reporting.step('Install recovery A as the starting point for the I2C update'):
                loaded = recovery.install()
                assert loaded['verified'] is True
                assert loaded['sha256'] == recovery.selected['files']['recovery']['sha256']
                assert loaded['data'] == baseline['data']
                assert_boot(loaded['boot'], 'A', baseline, recovery.selected['expect'])

            with reporting.step('Boot the pinned Linux profile automatically'):
                linux = recovery.boot_linux()
                assert linux['selection']['automatic'] is True
                assert linux['selection']['persistent_default_changed'] is False
                assert linux['selection']['selection'] == 'uboot-bootflow'
                assert all(linux['identity'][key] == value for key, value in recovery.selected['linux'].items())

            with recovery.i2c_inputs() as directory:
                with reporting.step('Verify the I2C updater is idle while MCU A runs'):
                    idle = recovery.updater('status', directory)
                    assert idle == {'state': 0, 'error': 0, 'boot_status': ord('A'), 'reset_mode': 0}

                with reporting.step('Interrupt the sender after 128 blocks; verify A remains active without a reset'):
                    interrupted = recovery.updater('interrupt', directory)
                    assert interrupted['exit_code'] == 86 and interrupted['blocks'] == 128
                    assert 'State: DONE' not in interrupted['log']
                    assert interrupted['after']['state'] in (1, 2)
                    assert interrupted['after']['error'] == 0
                    assert interrupted['after']['boot_status'] & 255 == ord('A')
                    assert interrupted['after']['reset_mode'] == 0

                with reporting.step('Retry with the official updater; verify the previous attempt is aborted and B reaches DONE'):
                    updated = recovery.updater('update', directory)
                    assert type(updated['exit_code']) is int and updated['exit_code'] == 0
                    assert updated['aborted_previous'] is True and updated['done'] is True
                    assert updated['after'] == {'state': 3, 'error': 0, 'boot_status': ord('A'), 'reset_mode': 1}

            with reporting.step('Power Linux off; verify the automatic commit and startup of MCU B'):
                committed = recovery.commit()
                assert committed['trigger'] == 'linux-poweroff' and committed['cpu_off'] is True
                assert_boot(committed['boot'], 'B', baseline, recovery.selected['expect'], committed=True)

            with reporting.step('Reboot normally and verify MCU B works without another commit'):
                rebooted = recovery.reboot()
                assert rebooted['cpu_off'] is True
                assert_boot(rebooted['boot'], 'B', baseline, recovery.selected['expect'])
                assert recovery.identity()['rp2350_hardware_uid'] == baseline['identity']['rp2350_hardware_uid']
                assert {'cpu_app_start', 'cpu_app_maskrom'} <= dut.firmware.apps(checkpoint='updated').keys()
                assert dut.power.status(checkpoint='updated')['BAT.voltage']

            with reporting.step('Verify the committed B bytes, cleared TBYB, invalidated A, partition table and Data'):
                flash = recovery.inspect_update()
                assert flash['normal_sha256'] == recovery.selected['files']['normal']['sha256']
                assert re.fullmatch('[0-9a-f]{64}', flash['expected_b_sha256'])
                assert flash['observed_b_sha256'] == flash['expected_b_sha256']
                assert flash['b_matches'] is True and flash['b_tbyb'] is False
                assert flash['a_header_erased'] is True
                assert flash['partition_table_sha256'] == baseline['partition_table_sha256']
                assert flash['data'] == baseline['data']
                assert_boot(flash['boot'], 'B', baseline, recovery.selected['expect'])
