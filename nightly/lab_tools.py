"""Invoke the standalone fo-lab offline tools; never import programmer internals."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def tool_path():
    return Path(os.environ.get('FO_LAB_TOOLS', '/opt/fo-lab-tools.pyz'))


def tool_sha256():
    try:
        return hashlib.sha256(tool_path().read_bytes()).hexdigest()
    except OSError as error:
        raise ValueError('fo-lab offline tools unavailable; build the nightly image with fo-lab-tools.pyz') from error


def mcu_image(*arguments):
    try:
        result = subprocess.run([sys.executable, str(tool_path()), 'mcu-image', *map(str, arguments)],
                                capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError('fo-lab MCU converter could not complete') from error
    if result.returncode:
        raise ValueError('fo-lab MCU converter failed: ' + result.stderr[-1000:].strip())
    try:
        value = json.loads(result.stdout)
    except ValueError as error:
        raise ValueError('Invalid fo-lab MCU converter receipt') from error
    if not isinstance(value, dict):
        raise ValueError('Invalid fo-lab MCU converter receipt')
    return value
