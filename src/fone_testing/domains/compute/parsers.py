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


TOP_HEADER = re.compile(r'^Threads: (\d+), ISR Time: [\d.]+%, Uptime: \d+h\d+m\d+s$', re.M)
TOP_ROW = re.compile(r'^(.*?)\s+(\S+)\s+(\d+)\s+0x[0-9a-f]{8}\s+(\d+)\s+(\d+)\s+(\d+)\s+([\d.]+)$', re.M)


def threads(text):
    # Rows follow cli_command_top: "%-25s %-20s %-10s %5d   0x%08lx %6lu %10lu %7zu %5.1f".
    # Application IDs and thread names are padded, not truncated, so numbers are matched from the right.
    text = clean(text)
    header = TOP_HEADER.findall(text)
    require(len(header) == 1, 'Incomplete MCU thread list header')
    rows = [{'thread': ' '.join(label.split()), 'state': state, 'priority': int(priority), 'stack': int(stack),
             'stack_min_free': int(minimum), 'heap': int(heap), 'cpu': float(cpu)}
            for label, state, priority, stack, minimum, heap, cpu in TOP_ROW.findall(text)]
    require(len(rows) == int(header[0]) > 0, 'MCU thread list does not match its thread count')
    require(all(row['stack_min_free'] <= row['stack'] for row in rows), 'Invalid MCU stack accounting')
    return {'threads': rows}
