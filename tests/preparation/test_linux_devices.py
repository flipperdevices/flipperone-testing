"""Strict initialization checks for built-in Flipper One devices, one result per device."""

import json
from pathlib import Path
import shlex

import pytest


@pytest.fixture(scope='module')
def devices(env):
    from labgrid.driver import SSHDriver

    ssh = env.get_target('dut0').get_driver(SSHDriver)
    # Drain already queued udev work; do not load drivers or repair the DUT here.
    ssh.run_check('udevadm settle --timeout=30', timeout=35)
    script = Path(__file__).with_name('linux_inventory.py').read_text()
    output = ssh.run_check('python3 -c ' + shlex.quote(script), timeout=45)
    snapshot = json.loads('\n'.join(output))
    evidence = Path('test-results')
    evidence.mkdir(exist_ok=True)
    (evidence / 'linux-devices.json').write_text(json.dumps(snapshot, indent=2) + '\n')
    for name, result in snapshot['diagnostics'].items():
        (evidence / f'{name}.txt').write_text(result.get('stdout', '') + result.get('stderr', '') + result.get('error', ''))
    return snapshot['devices']


def require(items, description, **fields):
    found = [item for item in items if all(item.get(key) == value for key, value in fields.items())]
    assert found, f'{description} missing; expected {fields}; observed: {items}'
    return found[0]


def require_i2c(devices, compatible, expected_driver):
    nodes = [d for d in devices['i2c'] if compatible in d['compatible']]
    return require(nodes, compatible, driver=expected_driver)


def test_analog_audio_initialized(devices):
    require_i2c(devices, 'nuvoton,nau8822', 'nau8822')
    card = require(devices['sound'], 'On-board analog audio', id='NAU8822', driver='asoc-simple-card')
    assert card['control'], f'NAU8822 ALSA control node missing: {card}'
    assert card['playback'], f'NAU8822 playback PCM missing: {card}'
    assert card['capture'], f'NAU8822 capture PCM missing: {card}'


@pytest.mark.parametrize('card_id', ['HDMI', 'DP0'], ids=['hdmi', 'displayport'])
def test_digital_audio_initialized(devices, card_id):
    card = require(devices['sound'], f'{card_id} audio', id=card_id, driver='asoc-simple-card')
    assert card['control'] and card['playback'], f'ALSA nodes missing: {card}'


def test_mcu_initialized(devices):
    require_i2c(devices, 'flipper,one-mcu', 'flipper-one-mcu')


@pytest.mark.parametrize('alias', ['ethernet0', 'ethernet1'])
def test_ethernet_initialized(devices, alias):
    of_path = devices['ethernet_aliases'][alias]
    assert of_path, f'Device-tree alias {alias} missing'
    interface = require(devices['net'], alias, of_path=of_path, driver='rk_gmac-dwmac')
    assert interface['phy_driver'], f'{alias}: Ethernet PHY driver not bound: {interface}'


def test_wifi_initialized(devices):
    radio = require(devices['wifi'], 'On-board Wi-Fi PHY', driver='mt7921u', usb_id='0e8d:7961')
    require(devices['net'], 'Wi-Fi network interface', driver='mt7921u', phy80211=radio['phy'])


def test_bluetooth_initialized(devices):
    require(devices['bluetooth'], 'On-board Bluetooth HCI', driver='btusb', usb_id='0e8d:7961')


def test_display_initialized(devices):
    card = require(devices['drm'], 'Built-in SPI display', driver='flipper_one_display')
    assert card['devnode'], f'DRM device node missing: {card}'
    assert any(c['status'] == 'connected' and '256x144' in c['modes'] for c in card['connectors']), card


def test_gpu_initialized(devices):
    render_nodes = [d for d in devices['drm'] if d['name'].startswith('renderD')]
    gpu = require(render_nodes, 'GPU render node', driver='panfrost')
    assert gpu['devnode'], f'GPU character device missing: {gpu}'


@pytest.mark.parametrize('name,expected_driver', [
    ('Flipper One Buttons', 'flipper-one-input'),
    ('Flipper One Touchpad', 'flipper-one-input'),
    ('Flipper One Headset', 'flipper-one-input'),
    ('Flipper One Software Buttons', 'flipper-one-input'),
    ('Flipper One Haptic', 'flipper-one-haptic'),
], ids=['buttons', 'touchpad', 'headset-detection', 'software-buttons', 'haptic'])
def test_input_device_initialized(devices, name, expected_driver):
    device = require(devices['input'], name, name=name, driver=expected_driver)
    assert device['events'], f'No evdev character device for {name}: {device}'


@pytest.mark.parametrize('name', ['link', 'wifi', 'eth0', 'eth1'])
def test_rgb_led_initialized(devices, name):
    led = require(devices['leds'], f'{name} RGB LED', name=f'flipper-one:rgb:{name}', driver='flipper-one-leds')
    assert set(led['colors']) == {'red', 'green', 'blue'}, led


def test_rtc_initialized(devices):
    rtc = require(devices['rtc'], 'HYM8563 RTC', driver='rtc-hym8563')
    assert rtc['devnode'] and rtc['date'], f'RTC device/date unavailable: {rtc}'


def test_ufs_initialized(devices):
    disks = devices['ufs']
    assert disks, 'No UFS logical units registered'
    for disk in disks:
        assert disk['controller']['driver'], f'UFS controller driver not bound: {disk}'
        assert disk['state'] == 'running' and int(disk['size'] or 0) > 0 and disk['devnode'], disk
