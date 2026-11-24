"""The workload tools of the DUT bundle, as commands the host builds.

The host builds every tool argv and checks its limits before any SSH call: a wrong
argument fails here with a ValueError instead of on the device, and the report shows
the real tool command. The DUT launcher only runs the resulting command plan.
"""
from fone_testing.runtime.component import Component


class StressNg:
    """stress-ng command lines; ``argv`` is the profile contract (GOLDEN_TOOL_ARGV)."""

    def cpu(self, seconds=120):
        if isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= 120:
            raise ValueError('stress-ng cpu run is bounded to 1-120 seconds')
        # stress-ng stops itself after --timeout; the launcher's bound covers start and metrics.
        return {'argv': ['stress-ng', '--cpu', '0', '--cpu-method', 'all', '--verify', '--timeout', f'{seconds}s',
                         '--metrics-brief'],
                'timeout_seconds': seconds + 30}


class Tools(Component):
    def __init__(self, context):
        super().__init__(context)
        self.stress_ng = StressNg()
