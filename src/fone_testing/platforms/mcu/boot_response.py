"""boot observations from the MCU diagnostic protocol."""
import re
from fone_testing.platforms.mcu.parsers import clean, require


def uptime(text):
    values = re.findall(r'(?:^|\n)Uptime: (\d+)h(\d+)m(\d+)s(?=\s|control>:|$)', clean(text))
    require(len(values) == 1, 'Incomplete MCU uptime response')
    h, m, s = map(int, values[0])
    require(m < 60 and s < 60, 'Invalid MCU uptime')
    return h * 3600 + m * 60 + s


def desktop(text):
    states = [line for line in clean(text).splitlines()
              if line.startswith(('running app:', 'no app is running'))]
    require(len(states) == 1, 'MCU desktop response missing or ambiguous')
    if states[0].rstrip() == 'no app is running':
        return {'running_app': None}
    running = re.fullmatch(r'running app: ([a-z0-9_]+)', states[0])
    require(running is not None, 'Malformed MCU running application')
    return {'running_app': running[1]}
