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

    def vm(self):
        # The qualified memory load is fixed (WORKLOAD_PARAMETERS); --vm-bytes is shared
        # across workers: two workers use 256 MiB each. 50 s bounds it inside the 60 s budget.
        return {'argv': ['stress-ng', '--vm', '2', '--vm-bytes', '512M', '--vm-keep', '--vm-method', 'all', '--verify',
                         '--abort', '--timeout', '45s', '--metrics-brief'],
                'log': 'memory-stress.log', 'result': 'memory-stress.json', 'timeout_seconds': 50}


class Memtester:
    """memtester command lines; its output is judged on the host (parsers.memtester)."""

    def check(self, memory='16M', iterations=1):
        if memory != '16M' or type(iterations) is not int or iterations != 1:
            raise ValueError('memtester is bounded to 16M and one complete iteration')
        # The rest of the stage budget bounds it. A caller's mask must not silently reduce
        # the mandatory integrity pass, so it is removed from the tool's environment.
        return {'argv': ['memtester', memory, str(iterations)], 'timeout_seconds': None,
                'unset_env': ['MEMTESTER_TEST_MASK'], 'return_output': True}


class Tools(Component):
    def __init__(self, context):
        super().__init__(context)
        self.stress_ng = StressNg()
        self.memtester = Memtester()
