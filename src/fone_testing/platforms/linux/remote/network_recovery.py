"""Bounded UART recovery of the recorded managed network interface."""
import ipaddress
import json
import subprocess
import time


def addresses(rows, link):
    matches = [row for row in rows if link.get('address') and row.get('address') == link['address']]
    if len(matches) > 1:
        matches = [row for row in matches if row.get('ifname') == link.get('ifname')]
    if not matches:
        matches = [row for row in rows if row.get('ifname') == link.get('ifname')]
    if len(matches) != 1:
        raise ValueError('Cannot uniquely rediscover the leased Linux network interface')
    return [row['local'] for row in matches[0].get('addr_info', [])
            if row.get('family') == 'inet' and row.get('scope') == 'global'
            and not ipaddress.ip_address(row['local']).is_loopback
            and not ipaddress.ip_address(row['local']).is_link_local]


def probe(request):
    deadline = time.monotonic() + 60
    while True:
        rows = json.loads(subprocess.check_output(['ip', '-j', 'address', 'show'], timeout=5))
        try:
            ready = addresses(rows, request['link'])
        except ValueError:
            ready = []
        if ready or time.monotonic() >= deadline:
            return rows
        time.sleep(1)
