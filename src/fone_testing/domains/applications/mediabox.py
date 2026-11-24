"""Boot the shipped MediaBox and verify video on the leased HDMI receiver."""
from itertools import groupby
import re
import time

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.infrastructure.lab.contracts import network_from_lease
from fone_testing.infrastructure.lab.lease import read_lease
from fone_testing.platforms.linux.scenarios import scenario_file
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step


class HdmiAnalyzer:
    def __init__(self, port):
        self.port = port
        self.transcript = []
        self.sync_losses = 0

    def ask(self, command, pattern):
        self.transcript.append('> ' + command)
        self.port.write(command.encode('ascii') + b'\r\n')
        deadline = time.monotonic() + 3
        response = bytearray()
        while time.monotonic() < deadline:
            response.extend(self.port.read_until(b'\r', 4096))
            if not response.endswith(b'\r'):
                continue
            line = response.decode('ascii', errors='backslashreplace').strip()
            response.clear()
            self.transcript.append(line)
            if line.startswith('SYNC LOSS'):
                self.sync_losses += 1
            match = re.fullmatch(pattern, line)
            if match:
                return match
        raise Failure('HDMI analyzer did not answer ' + command)

    def synchronize(self):
        # Opening the USB serial link does not clear a partial command in the
        # analyzer. Terminate that line before sending the first real query.
        self.transcript.append('> [synchronize command boundary]')
        self.port.write(b'\r\n')
        reply = self.port.read_until(b'\n', 4096)
        if reply:
            self.transcript.append(reply.decode('ascii', errors='backslashreplace').strip())
        self.port.reset_input_buffer()

    def select_1080p(self):
        self.synchronize()
        self.ask('GET ADDR', r'ADDR \d{2}')
        if self.ask('GET IN1 EDID', r'IN1 EDID (\d+)')[1] != '0':
            self.ask('SET IN1 EDID 0', r'IN1 EDID 0')
            self.ask('GET IN1 EDID', r'IN1 EDID 0')

    def signal(self):
        return self.ask('GET IN1 SIG STA', r'IN1 SIG STA ([01])')[1] == '1'

    def timing(self):
        return self.ask('GET IN1 VID INF', r'IN1 VID (?:FMT )?INF (.+)')[1]

    def crc(self):
        return int(self.ask('GET CRC VAL', r'CRC Value (\d+)')[1])

    def wait_for_picture(self):
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            if self.signal():
                mode, crc = self.timing(), self.crc()
                if mode.startswith('<1920x1080.p.60Hz.') and crc > 0:
                    return {'timing': mode, 'crc': crc}
            time.sleep(.7)
        raise Failure('HDMI analyzer did not lock to 1080p60 with a valid picture')

    def sample(self, values, seconds=8):
        start = time.monotonic()
        losses = self.sync_losses
        while time.monotonic() - start < seconds:
            mode = self.timing()
            if not mode.startswith('<1920x1080.p.60Hz.') or not self.signal():
                raise Failure(f'1080p60 HDMI lock was lost: {mode}')
            values.append(self.crc())
            time.sleep(.7)
        if self.sync_losses != losses or len(values) < 3 or 0 in values:
            raise Failure(f'Invalid HDMI CRC samples: {values}')


def paused_crc(samples):
    # A pause indicator can disappear during the sampling window.
    stable = [crc for crc, run in groupby(samples) if crc and len(list(run)) >= 3]
    if not stable:
        raise Failure(f'HDMI picture did not settle on pause: {samples}')
    return stable[-1]


def verify_motion(samples, phase):
    if len(set(samples)) < 2:
        raise Failure(f'HDMI CRC did not change during {phase}: {samples}')


class MediaBoxSmoke(Component):
    @step('Control Kodi: {action}')
    def kodi(self, action):
        response = self.context.shell.run(
            ['python3', '-c', scenario_file('media_playback').read_text(), action],
            'mediabox-kodi-' + action, timeout=35, script='media_playback.py')
        result = json_reply(response.stdout, 'mediabox-kodi-' + action)
        self.attach('Kodi ' + action, result)
        return result

    def exercise(self, analyzer, evidence):
        with self.step('Wait for Kodi Home and a picture at 1080p60'):
            self.kodi('menu')
            evidence['menu'] = analyzer.wait_for_picture()
        try:
            with self.step('Play the local H.264 clip and observe changing HDMI CRC'):
                playing = self.kodi('play')
                analyzer.sample(evidence['play'])
                verify_motion(evidence['play'], 'play')
            with self.step('Pause playback and observe a stable HDMI frame'):
                paused = self.kodi('pause')
                analyzer.sample(evidence['pause'])
                evidence['paused_crc'] = paused_crc(evidence['pause'])
                held = self.kodi('state')
                if (paused['speed'] != 0 or held['speed'] != 0 or paused['position'] <= playing['position']
                        or abs(held['position'] - paused['position']) > .25):
                    raise Failure('Kodi did not hold the playback position')
            with self.step('Resume playback and observe changing HDMI CRC again'):
                self.kodi('resume')
                analyzer.sample(evidence['resume'])
                verify_motion(evidence['resume'], 'resume')
                resumed = self.kodi('state')
                if resumed['speed'] != 1 or resumed['position'] <= held['position']:
                    raise Failure('Kodi playback did not advance after resume')
        finally:
            self.kodi('stop')
        evidence['menu_after_stop'] = analyzer.wait_for_picture()

    @step('Exercise an isolated MediaBox with the HDMI analyzer')
    def run(self, clip):
        import serial

        ctx = self.context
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
        evidence = {'play': [], 'pause': [], 'resume': [], 'uart': analyzer.transcript}
        try:
            with port:
                port.reset_input_buffer()
                analyzer.select_1080p()
                with ctx.dut.profiles.scenario('TV-Media-Box', media_smoke=True) as profile:
                    remote_clip = ctx.remote + '/mediabox-' + profile.request['token'] + '.mp4'
                    try:
                        ctx.shell.upload(remote_clip, clip.read_bytes(), 'mediabox-upload-clip')
                        clone = profile.create(media_clip=remote_clip)
                    finally:
                        ctx.shell.run(['rm', '-f', remote_clip], 'mediabox-remove-staged-clip', timeout=10)
                    booted = profile.boot(clone['name'], clone['subvolume'])
                    if booted['profile']['release'].get('BUILD_ID') != profile.original['media_build']:
                        raise Failure('The booted MediaBox build does not match the original Linux build')
                    self.exercise(analyzer, evidence)
        finally:
            self.attach('MediaBox HDMI samples and analyzer transcript', evidence)
