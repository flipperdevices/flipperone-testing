"""compute observations from the MCU diagnostic protocol and from DUT tool output."""
import re
from fone_testing.platforms.mcu.parsers import clean, require
from fone_testing.runtime.errors import Failure

MEMTESTER_CHECKS = (
    'Stuck Address', 'Random Value', 'Compare XOR', 'Compare SUB', 'Compare MUL',
    'Compare DIV', 'Compare OR', 'Compare AND', 'Sequential Increment', 'Solid Bits',
    'Block Sequential', 'Checkerboard', 'Bit Spread', 'Bit Flip', 'Walking Ones',
    'Walking Zeroes', '8-bit Writes', '16-bit Writes',
)


def memtester(text, expected_bytes):
    """Require a complete, unmasked pass, including the requested allocation.

    memtester exits 0 on a masked or short run too, so its exit code alone is no verdict.
    """
    if not isinstance(text, str):
        raise Failure('memtester output was not returned by the DUT')
    allocations = re.findall(r'got\s+\d+MB\s+\((\d+) bytes\)', text)
    if not allocations or int(allocations[-1]) != expected_bytes:
        raise Failure('memtester did not allocate the complete requested memory')
    if not re.search(r'^Loop 1/1:\s*$', text, re.M) or not re.search(r'^Done\.\s*$', text, re.M):
        raise Failure('memtester did not complete its full pass')
    # Some tests print progress/backspaces before their final 'ok'. Keep the
    # result's name and terminal status rather than accepting a count alone.
    checks = re.findall(r'^\s*([A-Za-z0-9][A-Za-z0-9 -]+?)\s*:[^\n]*\bok\s*$', text, re.M)
    if sorted(checks) != sorted(MEMTESTER_CHECKS):
        raise Failure('memtester did not complete all required integrity checks')
    return {'allocated_bytes': expected_bytes, 'iterations': 1, 'checks': checks}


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
