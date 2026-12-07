"""power observations from the MCU diagnostic protocol."""
import math
import re
from fone_testing.platforms.mcu.parsers import properties, require

# The firmware prints ABSENT instead of a number when a power IC does not answer, so it is
# an observation of its own and not a broken value.
ABSENT = 'n/a'
CHARGE_STATES = ('charged', 'charging', 'discharging',
                 # Firmware before the absent-value support named what it could not read.
                 'unknown', ABSENT)
# Every reading the firmware reports as a number with a unit.
READINGS = {'BAT.level': '%', 'BAT.voltage': 'mV', 'BAT.NTC': 'C',
            'USB.voltage': 'mV', 'charger.temperature': 'C'}
NUMBER = re.compile(r'(-?\d+(?:\.\d+)?)\s*(%|mV|C)')


def measured(value, name):
    """The reading `name` as a number, or None where the device reported none."""
    text = value[name]
    if text == ABSENT:
        return None
    number = NUMBER.fullmatch(text)
    require(number is not None and number[2] == READINGS[name] and math.isfinite(float(number[1])),
            'Invalid MCU power reading: ' + name)
    return float(number[1])


def power(text):
    value = properties(text)
    require(value.get('state') in CHARGE_STATES, 'Invalid MCU power state')
    for name in READINGS:
        require(name in value, 'Missing MCU power reading: ' + name)
        measured(value, name)
    level = measured(value, 'BAT.level')
    require(level is None or 0 <= level <= 100, 'Invalid battery percentage')
    require(value.get('charger.enabled') in ('0', '1', ABSENT), 'Invalid MCU charger enable flag')
    voltage = measured(value, 'BAT.voltage')
    require(voltage is None or voltage > 0, 'MCU reports no battery voltage')
    return value
