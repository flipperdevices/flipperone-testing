import os
import subprocess


def test_mcu_cli_is_usable_after_preparation():
    result = subprocess.run(['fo', 'uart', 'dut0', 'mcu-cli', 'device_info'],
                            check=True, capture_output=True, text=True, timeout=15)
    assert 'rp2350_hardware_uid' in result.stdout
    assert '53f7fa826042c38f' in result.stdout
    assert '93d73772' in result.stdout
    if os.environ.get('FO_STATE') == 'mcu-standalone':
        result = subprocess.run(['fo', 'uart', 'dut0', 'mcu-cli', 'desktop get_run_app'],
                                check=True, capture_output=True, text=True, timeout=15)
        assert 'no app is running' in result.stdout
        assert 'running app:' not in result.stdout
