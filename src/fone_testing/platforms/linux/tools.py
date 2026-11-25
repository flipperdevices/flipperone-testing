"""The workload tools of the DUT bundle, as commands the host builds.

The host builds every tool argv and checks its limits before any SSH call: a wrong
argument fails here with a ValueError instead of on the device, and the report shows
the real tool command. The DUT launcher only runs the resulting command plan.
"""
import hashlib
import ipaddress
import os
from pathlib import Path
import shlex
import tarfile

from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step

# Exit 95 means the bundle under $1 is absent or is not the host's: tools/SHA256SUMS and
# dut_runner.py must have the host digests $2 and $3, every bundle file the digest
# SHA256SUMS lists, and tools/bin/ must hold nothing SHA256SUMS does not list (its
# entries come first on the scenario's PATH). Every value is a positional parameter; the
# text never changes. The checks run in a subshell so a launch keeps its working
# directory, and the bundle check reads no stdin: the scenario reads its request from it.
# In a launch the check runs after the delivery check's exec (exit 97), so the two
# codes tell the host which delivery is missing.
# A SHA256SUMS line is 64 hex digits, two characters, then the name from column 67.
BUNDLE_CHECK = ('(cd -- "$1"'
                ' && printf "%s  %s\\n" "$2" tools/SHA256SUMS "$3" dut_runner.py'
                ' | sha256sum --check --status --strict -'
                ' && cd tools && sha256sum --check --status --strict SHA256SUMS </dev/null'
                ' && for entry in bin/* bin/.[!.]* bin/..?*; do'
                ' { [ -e "$entry" ] || [ -L "$entry" ]; } || continue;'
                ' cut -c67- SHA256SUMS | grep -qxF -e "$entry" || exit 95; done) || exit 95')
LAUNCH_GUARD = BUNDLE_CHECK + '; shift 3; exec "$@"'


def _digest(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def bundle_guard(context, *, launch):
    """The ``sh -c`` prefix that checks the DUT bundle against this host's files (and with ``launch`` runs the rest).

    The digests are taken from the host files on every call: the host keeps no record of
    what it delivered, since each root of the DUT has its own /var/tmp.
    """
    tools_dir = getattr(context.args, 'tools_dir', None)
    sums = Path(tools_dir).resolve() / 'SHA256SUMS' if tools_dir else None
    if sums is None or not sums.is_file():
        raise Failure('This run has no workload bundle (--nightly-tools-dir); dut.tools cannot run the workload tools')
    return ['sh', '-c', LAUNCH_GUARD if launch else BUNDLE_CHECK, 'fone-bundle-check', context.remote,
            _digest(sums), _digest(AGENTS_ROOT / 'workloads.py')]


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


class Iperf3:
    """The DUT's iperf3 server; its JSON is judged on the host (ethernet contracts.check_server)."""

    def server(self, bind, *, port=5207, seconds=100):
        try:
            address = ipaddress.ip_address(bind) if isinstance(bind, str) else None
        except ValueError:
            address = None
        # The value reaches a root command line: one literal unicast address, nothing else.
        if address is None or address.is_unspecified or address.is_multicast:
            raise ValueError('iperf3 must bind one concrete DUT address')
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('iperf3 needs a TCP port 1-65535')
        # 180 s leaves a 120 s client its connect and end-of-test margin.
        if type(seconds) is not int or not 1 <= seconds <= 180:
            raise ValueError('iperf3 server run is bounded to 1-180 seconds')
        # iperf3 has no server duration limit of its own: the launcher's bound stops it.
        return {'argv': ['iperf3', '--server', '--one-off', '--bind', bind, '--port', str(port), '--json'],
                'timeout_seconds': seconds, 'return_output': True, 'ready_tcp_port': port}


class Tools(Component):
    def __init__(self, context):
        super().__init__(context)
        self.stress_ng = StressNg()
        self.memtester = Memtester()
        self.iperf3 = Iperf3()

    def _check(self):
        """0 when the DUT holds this host's bundle, 95 when it is absent or stale."""
        response = self.context.shell.run(bundle_guard(self.context, launch=False), 'dut-tools-preflight', timeout=120,
                                          check=False, shown=['sha256sum', '--check', 'SHA256SUMS'],
                                          via=['bundle check'])
        if response.returncode not in (0, 95):
            raise Failure(f'dut-tools-preflight: the bundle check ended with exit {response.returncode}')
        return response.returncode

    @step('Verify the workload bundle on the DUT')
    def ensure(self):
        """Check by hash on the DUT on every call; deliver the bundle and the runner when they differ."""
        ctx = self.context
        if self._check() == 0:
            ctx.remote_created = True
            return
        tools_dir = Path(ctx.args.tools_dir).resolve()
        archive = Path(os.getenv('RUNNER_TEMP', '/tmp')) / ('nightly-tools-' + ctx.run_id + '.tar.gz')
        try:
            with self.step('Pack the workload tools and the DUT runner'):
                with tarfile.open(archive, 'w:gz') as tar:
                    tar.add(tools_dir, arcname='tools')
                    tar.add(AGENTS_ROOT / 'workloads.py', arcname='dut_runner.py')
            ctx.remote_created = True
            with self.step('Upload and extract the tools on the DUT'):
                ctx.shell.extract(archive, ctx.remote, 'upload-tools', timeout=240)
            with self.step('Verify passwordless sudo on the DUT'):
                ctx.shell.run(['sudo', '-n', 'true'], 'sudo-preflight')
            with self.step('Verify tool checksums and versions on the DUT'):
                # memtester prints its version line, then exits 1 on the unknown option.
                ctx.shell.script('cd ' + shlex.quote(ctx.remote + '/tools')
                                 + ' && sha256sum -c --quiet SHA256SUMS'
                                 + ' && bin/stress-ng --version && bin/fio --version && bin/iperf3 --version'
                                 + " && bin/memtester --version 2>&1 | grep '^memtester version '",
                                 'dut-tools-preflight', timeout=120)
        finally:
            archive.unlink(missing_ok=True)
        if self._check() != 0:
            raise Failure('the workload bundle on the DUT does not match the host bundle after delivery')
