"""power observations from the MCU diagnostic protocol."""
import math
import re
from fone_testing.platforms.mcu.parsers import properties, require


def power(text):
    value = properties(text)
    require(value.get('state') in ('charged', 'charging', 'discharging'), 'Invalid MCU power state')
    for name, unit in {'BAT.level': '%', 'BAT.voltage': 'mV', 'BAT.NTC': 'C',
                       'USB.voltage': 'mV', 'charger.temperature': 'C'}.items():
        require(name in value, 'Missing MCU power reading: ' + name)
        number = re.fullmatch(r'(-?\d+(?:\.\d+)?)\s*(%|mV|C)', value[name])
        require(number is not None and number[2] == unit and math.isfinite(float(number[1])),
                'Invalid MCU power reading: ' + name)
    require(0 <= float(value['BAT.level'].rstrip('%')) <= 100, 'Invalid battery percentage')
    require(value.get('charger.enabled') in ('0', '1'), 'Invalid MCU charger enable flag')
    require(float(value['BAT.voltage'].split()[0]) > 0, 'MCU reports no battery voltage')
    return value
