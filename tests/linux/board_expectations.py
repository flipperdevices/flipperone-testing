"""Acceptance contract for the lab's F0B1C2 engineering board with 8 GiB RAM.

These are product expectations, not values inferred from the DUT under test.
Keep board-specific topology and limits here; another board needs its own
explicit contract rather than silently skipping absent hardware.
"""

MODEL = 'Flipper One rev. F0B1C2'
CPU_ONLINE = '0-7'
CPU_COUNT = 8
CPU_POLICIES = (
    ('policy0', '0 1 2 3', 2016000),
    ('policy4', '4 5 6 7', 2208000),
)
MIN_RAM_KB = 7_900_000
THERMAL_ZONES = ('package-thermal', 'bigcore-thermal', 'littlecore-thermal', 'gpu-thermal',
                 'npu-thermal', 'ddr-thermal', 'bq28z620-0')
# Plausibility only: post-stress checkpoints legitimately read about 85 C.
THERMAL_MC = (-20_000, 105_000)
BATTERY_MV = (6000, 8800)
BATTERY_C = (0, 60)
CHARGER_C = (0, 85)

# Rail monitors are fitted on the engineering board.
POWER_ICS = (
    ('1-0023', 'rockchip,rk806', 'rk8xx-i2c'),
    ('2-006b', 'ti,bq25798', 'bq257xx'),
    ('2-0055', 'ti,bq28z620', 'bq27xxx-battery'),
    ('2-0020', 'nxp,pcal6416', 'pca953x'),
    ('2-0040', 'ti,ina4230', 'ina4230'),
    ('2-0041', 'ti,ina4230', 'ina4230'),
    ('2-0043', 'ti,ina4230', 'ina4230'),
    ('2-0044', 'ti,ina4230', 'ina4230'),
    ('2-0046', 'ti,ina4230', 'ina4230'),
    ('2-0045', 'ti,ina219', 'ina2xx'),
)
POWER_SUPPLIES = (
    ('bq28z620-0', 'Battery', 'bq27xxx-battery'),
    ('bq257xx-charger', 'USB', 'bq257xx-charger'),
    ('tcpm-source-psy-2-0022', 'USB', 'typec_fusb302'),
)
BATTERY_NAME = 'bq28z620-0'
ONBOARD_USB_LINKS = (
    ('1-1', '3431:6241', 'onboard-usb-dev', 480),
    ('2-1', '3431:6341', 'onboard-usb-dev', 5000),
    ('2-1.1', '0e8d:7961', 'usb', 5000),
)
TYPEC_PORTS = (('fcs,fusb302', 'typec_fusb302'), ('ti,hd3ss3220', 'hd3ss3220'))
MCU_FUNCTION_DRIVERS = tuple(('flipper-one-' + name, 'flipper-one-' + name)
                             for name in ('haptic', 'input', 'leds', 'typec'))
# These cells have no Linux drivers yet; check their registration together.
MCU_REGISTERED_FUNCTIONS = tuple('flipper-one-' + name for name in ('power', 'regulators', 'thermal'))
# With Linux stopped, the MCU power, PD and mux services drive these chips.
MCU_MAIN_BUS_DEVICES = {
    '0x20': 'PCAL6416 GPIO expander',
    '0x22': 'FUSB302 USB-PD controller',
    '0x47': 'HD3SS3220 USB-C mux',
    '0x55': 'BQ28Z620 fuel gauge',
    '0x6b': 'BQ25792 charger',
}
HEADSET_JACK = 'Flipper One NAU8822 flipper-one-headset-jack'
INPUT_DEVICES = (
    ('Flipper One Buttons', 'flipper-one-input'),
    ('Flipper One Touchpad', 'flipper-one-input'),
    (HEADSET_JACK, 'flipper-one-headset'),
    ('Flipper One Software Buttons', 'flipper-one-input'),
    ('Flipper One Haptic', 'flipper-one-haptic'),
    ('rk805 pwrkey', 'rk805-pwrkey'),
)
RGB_LEDS = ('link', 'wifi', 'eth0', 'eth1')
STATUS_LEDS = ('heartbeat', 'status')
