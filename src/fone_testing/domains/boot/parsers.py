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
    values = re.findall(r'^running app: ([a-z0-9_]+)$', clean(text), re.M)
    # RAM installation starts cpu_app_maskrom; its app ID survives CPU reboot.
    # Both app variants are accepted by fo-lab's ordinary Linux-ready contract.
    require(len(values) == 1 and values[0] in ('cpu_app_start', 'cpu_app_maskrom'),
            'MCU desktop is not running a CPU app')
    return {'running_app': values[0]}


def standalone_desktop(text):
    text = clean(text)
    require(len(re.findall(r'^no app is running\s*$', text, re.M)) == 1
            and not re.search(r'^running app:', text, re.M), 'MCU desktop still runs an app in standalone mode')
    return {'running_app': None}


def smoke_desktop(text):
    # The state-only MCU mode leaves CPU power unchanged.
    if re.search(r'^no app is running\s*$', clean(text), re.M):
        return standalone_desktop(text)
    return desktop(text)
