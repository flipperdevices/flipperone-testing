"""Common framing and property parsing for MCU diagnostic responses."""
import re

ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def clean(text):
    return ANSI.sub('', text).replace('\r', '')


def properties(text):
    pairs = re.findall(r'^([A-Za-z0-9_.]+)\s*:\s*(.*?)\s*$', clean(text), re.M)
    require(len(pairs) == len(dict(pairs)), 'Duplicate MCU property')
    return dict(pairs)
