"""Boot continuity expectations across product test checkpoints."""
from fone_testing.platforms.mcu.parsers import require


def continuous_uptime(before, after, elapsed):
    require(0 <= after - before and abs((after - before) - elapsed) <= 5,
            'MCU uptime discontinuity: possible unexpected reset')
