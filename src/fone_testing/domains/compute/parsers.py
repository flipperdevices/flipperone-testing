"""compute observations from the MCU diagnostic protocol."""
import re
from fone_testing.platforms.mcu.parsers import clean, require


def heap(text):
    names = ('Free heap size', 'Total heap size', 'Minimum heap size', 'Maximum heap block')
    # Heap's human-readable keys contain spaces, unlike property-style CLI output.
    pairs = re.findall(r'^(Free heap size|Total heap size|Minimum heap size|Maximum heap block): (\d+)$', clean(text), re.M)
    require(len(pairs) == 4 and len(dict(pairs)) == 4, 'Incomplete MCU heap response')
    value = {k: int(v) for k, v in pairs}
    free, total, minimum, block = (value[k] for k in names)
    require(0 < minimum <= free <= total and 0 < block <= free, 'Invalid MCU heap accounting')
    return value
