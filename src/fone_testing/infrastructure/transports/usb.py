"""Read host USB enumeration for one vendor/product pair."""
import json
import os
from pathlib import Path
import re
import subprocess


def devices(vendor, product):
    if not all(re.fullmatch(r'[0-9a-f]{4}', value) for value in (vendor, product)):
        raise ValueError('USB vendor and product must be four lowercase hex digits')
    if os.name == 'nt':
        pattern = 'USB\\VID_' + vendor.upper() + '&PID_' + product.upper() + '\\*'
        source = ("$ErrorActionPreference='Stop'; @(Get-PnpDevice -PresentOnly -ErrorAction Stop "
                  + "| Where-Object InstanceId -Like '" + pattern + "' | ForEach-Object { [pscustomobject]@{"
                  + "serial=($_.InstanceId -split '\\\\')[-1]; status=[string]$_.Status; "
                  + "name=$_.FriendlyName} }) | ConvertTo-Json -Compress")
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', source],
                                capture_output=True, text=True, timeout=30, check=True)
        observed = json.loads(result.stdout) if result.stdout.strip() else []
        return observed if isinstance(observed, list) else [observed]
    result = []
    for node in Path('/sys/bus/usb/devices').glob('*'):
        try:
            if ((node / 'idVendor').read_text().strip() == vendor
                    and (node / 'idProduct').read_text().strip() == product):
                result.append({'serial': (node / 'serial').read_text().strip(), 'status': 'OK',
                               'name': (node / 'product').read_text().strip()})
        except FileNotFoundError:
            continue
    return result
