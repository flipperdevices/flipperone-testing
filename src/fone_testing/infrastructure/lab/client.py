"""The only place that runs `fo`, the job's client of the fo-lab runner.

fo-lab owns the hardware: it flashes, resets and restores the DUT with privileges a
job does not have. Everything the framework asks of it is one of the command lines
below, so this file is the whole contract with the runner.
"""
from pathlib import Path
import os
from contextlib import contextmanager
from fone_testing.infrastructure.equipment.hdmi import HdmiAnalyzer
import base64
import hashlib
import json
import re
import shlex
import time
import uuid
import zlib

from fone_testing.infrastructure.lab.contracts import network_from_lease
from fone_testing.infrastructure.lab.lease import read_lease, ssh_network
from fone_testing.reporting.evidence.redaction import scrub_json
from fone_testing.runtime.artifacts import read_json, write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure, require_available
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from fone_testing.runtime.steps import step

DUT = 'dut0'
# A getty's prompt, with or without automatic login. fo-lab accepts the same sign of life.
CONSOLE_LOGIN = 'login: '


def state_command(state, report):
    """Bring the DUT to a state without flashing; fo-lab may reset it to get there."""
    return ['fo', 'state', DUT, state, '--report', str(report)]


def prepare_command(manifest, report=None):
    """Install the versions a manifest pins and leave the DUT running Linux."""
    argv = ['fo', 'prepare', DUT, '--manifest', str(manifest), '--state', 'linux']
    return argv + ['--report', str(report)] if report else argv


def upload_command(path):
    """Hand an artifact to fo-lab, which keeps it by SHA-256 for a later prepare."""
    return ['fo', 'upload', str(path)]


def uart_command(uart, line=None, *, timeout, expect=None):
    """Read a leased UART until its prompt, a pattern or the timeout.

    With a line, that line is sent first. Without one nothing is written to the UART.
    """
    argv = ['fo', 'uart', DUT, uart] + ([line] if line is not None else []) + ['--timeout', str(timeout)]
    return argv + ['--expect', expect] if expect else argv


def wait_command(resource, timeout):
    """Wait until a leased device node is back after the device re-enumerated."""
    return ['fo', 'wait', DUT, resource, '--timeout', str(timeout)]


class Lab(Component):
    @step('Prepare the {state} runtime state through fo-lab')
    def ready(self, state, report):
        return self._ready(state, report)

    def _ready(self, state, report):
        """Bring the DUT to a state and return fo-lab's report of it, verified.

        fo-lab writes the report file and may put credentials in it. A report
        left by an earlier request is removed first, so it cannot pass for this
        one, and only a scrubbed copy stays on disk whatever the outcome.
        """
        require_available(self.resources)
        report = Path(report)
        report.unlink(missing_ok=True)
        try:
            self.resources.commands.run(state_command(state, report), 'initial-state', timeout=240)
            response = read_json(report)
        finally:
            self._scrub(report)
        observed = response.get('report', {})
        if response.get('ok') is not True or observed.get('ok') is not True or observed.get('state') != state:
            raise Failure('fo-lab did not prepare the requested runtime state: ' + state)
        return response

    def _scrub(self, report):
        if not report.exists():
            return
        try:
            write_json(report, scrub_json(read_json(report), self.resources.secrets))
        except (OSError, ValueError):
            # An interrupted fo-lab can leave partial JSON that cannot be scrubbed.
            report.unlink(missing_ok=True)

    @step('Run fo-lab MCU recovery operation {action}')
    def mcu_recovery(self, action: str, *, sha256: str | None = None, scenario: str | None = None) -> dict:
        if action not in ('begin', 'invalidate', 'load', 'linux', 'commit', 'reboot',
                          'inspect', 'inspect-recovery', 'restore'):
            raise Failure('Unsupported MCU recovery operation')
        purpose = 'cleanup' if action == 'restore' else 'operation'
        require_available(self.resources, purpose=purpose)
        label = 'mcu-recovery-' + action
        path = self.resources.output / (label + '.json')
        argv = ['fo', 'mcu-recovery', DUT, action, '--report', str(path)]
        if sha256:
            argv += ['--sha256', sha256]
        if scenario:
            argv += ['--scenario', scenario]

        def capture_report():
            self._scrub(path)
            if path.exists():
                response = read_json(path)
                self.attach('MCU recovery ' + action, response)
                return response

        path.unlink(missing_ok=True)
        try:
            self.resources.commands.run(argv, label, timeout=900, purpose=purpose)
        except BaseException as error:
            # fo also writes a report on failure. Keep it before the next case reuses the path.
            try:
                capture_report()
            except Exception as evidence_error:
                error.add_note('MCU recovery report unavailable: ' + str(evidence_error))
            raise
        response = capture_report()
        report = response.get('report') if isinstance(response, dict) else None
        if (not isinstance(report, dict) or response.get('ok') is not True or report.get('ok') is not True
                or report.get('operation') != 'mcu-recovery' or report.get('action') != action):
            raise Failure('Invalid fo-lab MCU recovery report for ' + action)
        return report

    @step('Switch the leased DUT runtime to {state} through fo-lab')
    def switch_runtime(self, state):
        require_available(self.resources)
        if state not in ('mcu-standalone', 'linux'):
            raise Failure('Unsupported qualification runtime state')
        ctx = self.resources
        # A failed transition must not leave the collector using stale SSH data.
        ctx.network = None
        ctx.runtime_state = None
        self.ready(state, ctx.output / ('runtime-' + state + '.json'))
        ctx.runtime_state = state
        if state == 'linux':
            ctx.network = network_from_lease(read_lease())
        self.attach('Verified runtime state', {'state': state})

    @step('Refresh the leased SSH transport without requesting a DUT reset')
    def refresh_network(self):
        """Read the current lease transport without requesting a DUT state/reset.

        A failed state request still refreshes the host's atomic lease file.
        Readiness is deliberately not inferred here; recovery verifies the SSH
        host key and the observed filesystem/profile identity independently.
        """
        duts = read_lease().get('duts', [])
        if len(duts) != 1 or duts[0].get('name') != DUT:
            raise Failure('Recovery requires the current single-DUT lease')
        if duts[0].get('network') is None:
            self.resources.network = None
            return None
        self.resources.network = dict(ssh_network(duts[0]))
        return self.resources.network

    @step('Run a bounded recovery probe through the leased CPU console without resetting the DUT')
    def console_probe(self, source, network, timeout=80, *, request=None, entrypoint='probe'):
        """Execute a framed recovery probe using only fo uart, independently of SSH."""
        if not isinstance(entrypoint, str) or not re.fullmatch(r'[a-z_][a-z0-9_]*', entrypoint):
            raise ValueError('Invalid console probe entrypoint')
        username, password = network['username'], network.get('password')
        if not re.fullmatch(r'[a-z_][a-z0-9_-]*', username):
            raise Failure('Invalid leased console account')
        if password is not None and (not isinstance(password, str) or any(c in password for c in '\r\n\0')):
            raise Failure('Console recovery requires a single-line leased password')
        if password:
            if password not in self.resources.secrets:
                self.resources.secrets.append(password)
            if self.reporting is not None:
                self.reporting.register_secret(password)
        marker = 'FONE_CONSOLE_' + uuid.uuid4().hex
        begin, end = marker + '_BEGIN', marker + '_END'
        wrapped = ('import json\nnamespace={"__name__":"fone_console_probe"}\ntry:\n'
                   + ' exec(' + repr(source) + ', namespace)\n'
                   + ' value=namespace[' + repr(entrypoint) + '](json.loads(' + repr(json.dumps(request)) + '))\n'
                   + ' reply={"status":"passed","value":value}\n'
                   + 'except Exception as error:\n reply={"status":"failed","error":str(error)}\n'
                   + 'print(' + repr(begin) + '+json.dumps(reply)+' + repr(end) + ',flush=True)\n')
        encoded = base64.b64encode(zlib.compress(wrapped.encode())).decode()
        if len(encoded) > 3000:
            raise Failure('Console recovery probe exceeds the bounded payload size')
        shell_prompt = r'(?:[\w.-]+@[\w.-]+:[^\r\n]*|(?:-?bash|sh)(?:-\d+(?:\.\d+)*)?)[#$] '
        def uart(line, expect, seconds, shown=None, via=()):
            argv = ['fo', 'uart', '--timeout', str(seconds), '--expect', expect,
                    DUT, 'cpu-console', '--', line]
            response = self.resources.commands.run(argv, 'user-update-console-recovery', timeout=seconds + 5,
                                                 shown=[line] if shown is None else shown,
                                                 via=['fo uart cpu-console', *via])
            return response.stdout.decode(errors='replace')
        observed = uart('\x03', 'login: |' + shell_prompt, 10)
        if not re.search(shell_prompt, observed):
            # A blank distinguishes an interactive getty from its automatic-login banner.
            observed = uart('', 'login: |' + shell_prompt, 10)
        if not re.search(shell_prompt, observed):
            observed = uart(username, 'Password: |' + shell_prompt, 10)
            if not re.search(shell_prompt, observed):
                if password is None:
                    raise Failure('The managed lease has no console password')
                observed = uart(password, 'login: |' + shell_prompt, 10, shown=['<console password>'])
        if not re.search(shell_prompt, observed):
            raise Failure('Could not authenticate the leased CPU console')
        try:
            # A single 2 KiB UART write lost bytes on the real bench. Wait for
            # an acknowledgement after each short line, then verify the whole
            # payload before executing anything from it.
            transfer_deadline = time.monotonic() + 15
            def transfer(line, expect):
                remaining = min(5, transfer_deadline - time.monotonic())
                if remaining <= 0:
                    raise Failure('CPU console recovery payload transfer timed out')
                return uart(' HISTFILE=/dev/null; ' + line, expect, remaining,
                            shown=['recovery-probe transfer'])
            for offset in range(0, len(encoded), 128):
                ack = marker + '_PART_' + str(offset)
                assignment = '_fone_probe=' if offset == 0 else '_fone_probe="$_fone_probe"'
                transfer(assignment + shlex.quote(encoded[offset:offset + 128])
                         + "; printf '\\n" + ack + "\\n'", r'\r?\n' + ack + r'\r?\n')
            hash_marker = marker + '_HASH_'
            digest = 'import hashlib,sys;print("\\n' + hash_marker + '"+hashlib.sha256(sys.argv[1].encode()).hexdigest(),flush=True)'
            observed = transfer(shlex.join(['python3', '-c', digest]) + ' "$_fone_probe"',
                                r'\r?\n' + hash_marker + r'[0-9a-f]{64}\r?\n')
            if hash_marker + hashlib.sha256(encoded.encode()).hexdigest() not in observed:
                raise Failure('CPU console recovery payload checksum mismatch; probe was not executed')
            decoder = 'import base64,sys,zlib;exec(zlib.decompress(base64.b64decode(sys.argv[1],validate=True)))'
            command = ' HISTFILE=/dev/null; ' + shlex.join(['sudo', '-n', 'python3', '-c', decoder]) + ' "$_fone_probe"'
            observed = uart(command, end, timeout, shown=['recovery-probe'], via=['sudo', 'python3 -c'])
            match = re.search(re.escape(begin) + r'(.*?)' + re.escape(end), observed, re.S)
            if match is None:
                raise Failure('CPU console recovery did not return its complete framed receipt')
            reply = json.loads(match[1])
            if reply.get('status') != 'passed':
                raise Failure('CPU console recovery failed: ' + str(reply.get('error')))
            return reply['value']
        finally:
            try:
                uart('exit', 'login: ', 10)
            except Failure as error:
                # Unit shutdown is already attested; fo state can also use an existing shell.
                self.attach('CPU console logout diagnostic', {'error': str(error)})

    @step('Discover the current address of the leased Linux network interface without resetting it')
    def discover_network(self, network, link):
        if not isinstance(link, dict) or not link.get('ifname'):
            raise Failure('Missing original leased network interface identity')
        from fone_testing.platforms.linux.remote.network_recovery import addresses as observed_addresses
        rows = self.console_probe((LINUX_REMOTE_ROOT / 'network_recovery.py').read_text(),
                                  network, timeout=80, request={'link': link})
        if not isinstance(rows, list):
            raise Failure('Missing original leased network interface identity')
        try:
            addresses = observed_addresses(rows, link)
        except ValueError as error:
            raise Failure(str(error)) from None
        if not addresses:
            raise Failure('The leased Linux network interface has no usable IPv4 address')
        address = network['address'] if network.get('address') in addresses else addresses[0]
        return {**network, 'address': address}

    @step('Upload {what} to fo-lab')
    def upload(self, what, path, label, timeout):
        return self.resources.commands.run(upload_command(path), label, timeout=timeout)

    @step('Write the candidate and start Linux through fo-lab')
    def prepare(self, manifest, report):
        """Install a candidate and return fo-lab's report of it; only a scrubbed copy stays on disk."""
        require_available(self.resources)
        report = Path(report)
        report.unlink(missing_ok=True)
        try:
            self.resources.commands.run(prepare_command(manifest, report), 'prepare', timeout=1500)
            return read_json(report)
        finally:
            self._scrub(report)

    @step('Send "{line}" to the MCU console and read its reply')
    def mcu_cli(self, line, label, timeout, *, purpose='operation'):
        """What the MCU console printed for one command, up to its next prompt."""
        options = {} if purpose == 'operation' else {'purpose': purpose}
        return self.resources.commands.run(uart_command('mcu-cli', line, timeout=timeout), label, timeout=timeout + 10,
                                         shown=line, via=['fo uart mcu-cli'], **options)

    @step('Watch the CPU console for a login prompt, at most {timeout} s')
    def await_console_login(self, timeout):
        """Return when the CPU console shows a login prompt; nothing is written to it.

        Unlike a state request this cannot disturb a DUT that is still booting.
        Only output that arrives after the call started counts.
        """
        response = self.resources.commands.run(
            uart_command('cpu-console', timeout=timeout, expect=CONSOLE_LOGIN),
            'await-console-login', timeout=timeout + 10, check=False)
        if response.returncode:
            raise Failure(f'No login prompt on the CPU console within {timeout} seconds')

    @step('Wait for the host to enumerate the leased DUT USB device')
    def wait_usb(self):
        return self.resources.commands.run(wait_command('dut-usb', 30), 'usb-after-reboot', timeout=35, check=False)

    @contextmanager
    def hdmi_analyzer(self):
        """Open only the leased analyzer and always close its serial port."""
        import serial

        lease = read_lease()
        network_from_lease(lease)
        dut = lease['duts'][0]
        uart = dut['uarts'].get('hdmi-rx', {})
        path = f'/dev/fo/{dut["place"]}/hdmi-rx'
        if dut.get('kind') != 'probe' or uart.get('path') != path or uart.get('baud') != 57600:
            raise Failure('MediaBox smoke requires the leased hdmi-rx UART at 57600 baud')
        port = serial.Serial(baudrate=uart['baud'], timeout=.25, write_timeout=1, exclusive=True)
        port.dtr = False
        port.rts = False
        port.port = path
        analyzer = HdmiAnalyzer(port)
        try:
            with port:
                port.reset_input_buffer()
                yield analyzer
        finally:
            if port.is_open:
                port.close()
            if self.reporting is not None:
                self.reporting.attach_text('HDMI analyzer transcript', '\n'.join(analyzer.transcript))

    def reboot_after_crash(self, guard):
        """Resume this candidate only after fo-lab confirms the same incident and runtime."""
        ctx = self.resources
        require_available(ctx)
        event_id = guard.fault['event_id']
        ctx.network = ctx.runtime_state = None
        report = ctx.output / 'mcu-crash-reboot.json'
        report.unlink(missing_ok=True)
        try:
            ctx.commands.run(['fo', 'mcu-crash-reboot', guard.dut['name'], event_id, '--report', str(report)],
                             'mcu-crash-reboot', timeout=240)
            response = read_json(report)
        finally:
            self._scrub(report)
        result = response.get('report', {})
        state = result.get('state')
        if (response.get('ok') is not True or result.get('ok') is not True
                or result.get('event_id') != event_id or state not in ('linux', 'integration', 'mcu-standalone', 'mcu')):
            raise Failure('No verified runtime after MCU crash')
        lease = read_lease()
        current = lease.get('duts', [])
        if (lease.get('lease') != guard.lease or len(current) != 1
                or current[0].get('place') != guard.dut['place'] or current[0].get('name') != guard.dut['name']):
            raise Failure('DUT lease changed during MCU recovery')
        if state in ('linux', 'integration'):
            ctx.network = ssh_network(current[0])
            ctx.shell.run(['true'], 'ssh-after-mcu-crash', timeout=20)
        ctx.runtime_state = state
        return state

    def crash_report(self, dut, output):
        """Read a pre-reset report. Older job images can lack this command."""
        report = output / 'diagnostics' / 'mcu-crashes' / (dut['place'] + '.json')
        report.parent.mkdir(parents=True, exist_ok=True)
        report.unlink(missing_ok=True)
        try:
            result = self.resources.commands.run(['fo', 'mcu-crash-report', dut['name'], '--report', str(report)],
                                                 'mcu-crash-report', timeout=150, check=False, purpose='diagnostic')
            if not report.is_file():
                error = ('Job CLI lacks mcu-crash-report support' if result.returncode == 2
                         else 'fo-lab returned no MCU crash report')
                write_json(report, {'ok': False, 'error': error})
        except (Failure, OSError, ValueError) as error:
            write_json(report, {'ok': False, 'error': str(error)})
        finally:
            self._scrub(report)
        if not report.is_file():
            return {'ok': False, 'error': 'Invalid MCU crash report'}
        value = read_json(report)
        return value.get('report', value)

    @step('Collect the leased console events and scrubbed transcripts')
    def console_evidence(self, *, directory: Path | None = None):
        from fone_testing.infrastructure.lab.lease import lease_passwords
        from fone_testing.reporting.evidence.probe import export_probe_events

        output = (self.resources.output if directory is None else Path(directory)).resolve()
        relative = output.relative_to(self.resources.output.resolve()).as_posix()
        canonical = self.resources.output / 'probe-evidence.json'
        # A failed newer capture must not leave the older snapshot authoritative.
        canonical.unlink(missing_ok=True)
        log_dir = os.getenv('FO_LOG_DIR')
        if not log_dir:
            raise Failure('FO_LOG_DIR is required to collect leased console evidence')
        lease = read_lease()
        if not isinstance(lease, dict) or not isinstance(lease.get('duts'), list):
            raise Failure('Invalid lease contract for console evidence')
        for password in lease_passwords(lease):
            if password not in self.resources.secrets:
                self.resources.secrets.append(password)
        # Wait for the host's automatic SWD snapshot before exporting the final
        # event stream. This command observes the crash; it performs no reset.
        for dut in lease['duts']:
            flag = Path(log_dir) / dut['place'] / 'crash_detected.flag'
            if flag.is_file():
                self.crash_report(dut, output)
        exported = export_probe_events(log_dir, output / 'debug-probe-events',
                                       self.resources.secrets, lease=lease)
        from fone_testing.reporting.evidence.archive import transcripts
        from fone_testing.reporting.evidence.sanitize import Sanitizer
        transcript_manifest = transcripts(log_dir, output / 'diagnostic-transcripts',
                                          Sanitizer(self.resources.secrets), lease=lease)
        snapshot = {
            **exported, 'transcripts': transcript_manifest,
            'source_directory': relative,
            'raw_captures_retained_on_lab_host': True,
            'note': 'Decoded diagnostic transcripts are scrubbed before export; raw binaries and serial.jsonl remain on the lab host.'}
        write_json(output / 'probe-evidence.json', snapshot)
        if output != self.resources.output:
            write_json(canonical, snapshot)
        return {**exported, 'transcripts': transcript_manifest}
