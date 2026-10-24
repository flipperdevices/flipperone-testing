"""Linux device assertions shared by smoke and integration checkpoints."""
from reporting.steps import step
import pytest


@step('Compare Linux build, kernel and profile with the selected image')
def assert_linux_identity(identity, expected, reporting):
    observed = identity.as_dict()
    reporting.attach_json('Linux identity comparison', {'expected': expected, 'observed': observed})
    for name in ('BUILD_ID', 'kernel', 'profile'):
        assert observed[name] == expected[name], f'{name}: expected {expected[name]!r}, observed {observed[name]!r}'


def require(items, description, reporting=None, **fields):
    found = [item for item in items if all(item.get(key) == value for key, value in fields.items())]
    if reporting is not None:
        reporting.attach_json(description, {'expected': fields, 'observed': found or items})
    assert found, f'{description} missing; expected {fields}; observed: {items}'
    return found[0]


def require_i2c(devices, compatible, expected_driver, reporting=None):
    nodes = [d for d in devices['i2c'] if compatible in d['compatible']]
    return require(nodes, compatible, driver=expected_driver, reporting=reporting)


class LinuxDevices:
    @step('Verify analog audio drivers and ALSA nodes')
    def test_analog_audio_initialized(self, devices, reporting):
        require_i2c(devices, 'nuvoton,nau8822', 'nau8822', reporting=reporting)
        card = require(devices['sound'], 'On-board analog audio', id='NAU8822', driver='asoc-simple-card', reporting=reporting)
        assert card['control'], f'NAU8822 ALSA control node missing: {card}'
        assert card['playback'], f'NAU8822 playback PCM missing: {card}'
        assert card['capture'], f'NAU8822 capture PCM missing: {card}'

    @pytest.mark.parametrize('card_id', ['HDMI', 'DP0'], ids=['hdmi', 'displayport'])
    @step('Verify digital audio drivers and ALSA nodes')
    def test_digital_audio_initialized(self, devices, card_id, reporting):
        card = require(devices['sound'], f'{card_id} audio', id=card_id, driver='asoc-simple-card', reporting=reporting)
        assert card['control'] and card['playback'], f'ALSA nodes missing: {card}'

    @step('Verify the Linux MCU driver is initialized')
    def test_mcu_initialized(self, devices, reporting):
        require_i2c(devices, 'flipper,one-mcu', 'flipper-one-mcu', reporting=reporting)

    @pytest.mark.parametrize('alias', ['ethernet0', 'ethernet1'])
    @step('Verify the Ethernet controller and PHY driver')
    def test_ethernet_initialized(self, devices, alias, reporting):
        of_path = devices['ethernet_aliases'][alias]
        assert of_path, f'Device-tree alias {alias} missing'
        interface = require(devices['net'], alias, of_path=of_path, driver='rk_gmac-dwmac', reporting=reporting)
        assert interface['phy_driver'], f'{alias}: Ethernet PHY driver not bound: {interface}'

    @step('Verify the Wi-Fi PHY and network interface')
    def test_wifi_initialized(self, devices, reporting):
        radio = require(devices['wifi'], 'On-board Wi-Fi PHY', driver='mt7921u', usb_id='0e8d:7961', reporting=reporting)
        require(devices['net'], 'Wi-Fi network interface', driver='mt7921u', phy80211=radio['phy'], reporting=reporting)

    @step('Verify the Bluetooth HCI driver')
    def test_bluetooth_initialized(self, devices, reporting):
        require(devices['bluetooth'], 'On-board Bluetooth HCI', driver='btusb', usb_id='0e8d:7961', reporting=reporting)

    @step('Verify the display driver and connected panel mode')
    def test_display_initialized(self, devices, reporting):
        card = require(devices['drm'], 'Built-in SPI display', driver='flipper_one_display', reporting=reporting)
        assert card['devnode'], f'DRM device node missing: {card}'
        assert any(c['status'] == 'connected' and '256x144' in c['modes'] for c in card['connectors']), card

    @step('Verify the GPU driver and render node')
    def test_gpu_initialized(self, devices, reporting):
        render_nodes = [d for d in devices['drm'] if d['name'].startswith('renderD')]
        gpu = require(render_nodes, 'GPU render node', driver='panfrost', reporting=reporting)
        assert gpu['devnode'], f'GPU character device missing: {gpu}'

    @pytest.mark.parametrize('name,expected_driver', [
        ('Flipper One Buttons', 'flipper-one-input'),
        ('Flipper One Touchpad', 'flipper-one-input'),
        ('Flipper One Headset', 'flipper-one-input'),
        ('Flipper One Software Buttons', 'flipper-one-input'),
        ('Flipper One Haptic', 'flipper-one-haptic'),
    ], ids=['buttons', 'touchpad', 'headset-detection', 'software-buttons', 'haptic'])
    @step('Verify the input driver and evdev nodes')
    def test_input_device_initialized(self, devices, name, expected_driver, reporting):
        device = require(devices['input'], name, name=name, driver=expected_driver, reporting=reporting)
        assert device['events'], f'No evdev character device for {name}: {device}'

    @pytest.mark.parametrize('name', ['link', 'wifi', 'eth0', 'eth1'])
    @step('Verify the RGB LED driver and color channels')
    def test_rgb_led_initialized(self, devices, name, reporting):
        led = require(devices['leds'], f'{name} RGB LED', name=f'flipper-one:rgb:{name}', driver='flipper-one-leds', reporting=reporting)
        assert set(led['colors']) == {'red', 'green', 'blue'}, led

    @step('Verify the RTC driver and readable date')
    def test_rtc_initialized(self, devices, reporting):
        rtc = require(devices['rtc'], 'HYM8563 RTC', driver='rtc-hym8563', reporting=reporting)
        assert rtc['devnode'] and rtc['date'], f'RTC device/date unavailable: {rtc}'

    @step('Verify the UFS controller and logical units')
    def test_ufs_initialized(self, devices, reporting):
        disks = devices['ufs']
        reporting.attach_json('Observed UFS logical units', disks)
        assert disks, 'No UFS logical units registered'
        for disk in disks:
            assert disk['controller']['driver'], f'UFS controller driver not bound: {disk}'
            assert disk['state'] == 'running' and int(disk['size'] or 0) > 0 and disk['devnode'], disk
