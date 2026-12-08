"""Serial protocol of the leased HDMI analyzer."""
import re
import time
from fone_testing.runtime.errors import Failure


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

    def picture(self):
        signal = self.signal()
        return {'signal': signal, 'timing': self.timing() if signal else None,
                'crc': self.crc() if signal else None}

    def sample(self, seconds=8):
        start, losses = time.monotonic(), self.sync_losses
        values = []
        while time.monotonic() - start < seconds:
            values.append(self.picture())
            time.sleep(.7)
        return {'samples': values, 'sync_losses': self.sync_losses - losses}
