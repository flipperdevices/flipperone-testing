#!/usr/bin/env python3
"""Uploaded to a leased DUT; stdin contains credentials, stdout only safe results.

Temporary NetworkManager profiles never replace the Ethernet route or DNS.
A systemd timer restores Wi-Fi even if SSH/the test process is killed.
"""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid


class WifiFailure(RuntimeError):
    def __init__(self, message, diagnostics):
        super().__init__(message)
        self.diagnostics = diagnostics


def command(argv, timeout=15, *, check=True, returncode=False):
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, 'LC_ALL': 'C'})
    if check and proc.returncode:
        # nmcli arguments/output can include a PSK. Do not propagate either.
        reason = ''
        if argv[0] == 'nmcli':
            output = (proc.stdout + proc.stderr).lower()
            for phrase, category in (
                ('already scanning', 'scan-busy'),
                ('network could not be found', 'network-not-found'),
                ('secrets were required', 'missing-secrets'),
                ('ip configuration could not', 'ip-configuration'),
                ('supplicant failed', 'supplicant-failed'),
                ('device disconnected', 'device-disconnected'),
            ):
                if phrase in output:
                    reason = ' (' + category + ')'
                    break
        raise RuntimeError(argv[0] + ' failed with exit ' + str(proc.returncode) + reason)
    return proc.returncode if returncode else proc.stdout.strip()


def nm(*args, timeout=15, check=True):
    return command(['nmcli', '--wait', str(min(90, timeout - 2)), *args], timeout, check=check)


def directed_scan(interface, ap):
    # RequestScan only queues a scan. A new/reconfigured AP can reuse a BSSID
    # whose old SSID is still cached. If the first scan precedes AP readiness,
    # request another within the same deadline instead of only polling its cache.
    started = time.monotonic()
    deadline = started + 20
    next_request = started
    scan = {'status': 'not-visible', 'ssid': ap['ssid'], 'bssid': ap['bssid'],
            'band': ap['band'], 'requested': False, 'requests': 0, 'polls': 0}
    while time.monotonic() < deadline:
        now = time.monotonic()
        if (not scan['requested'] or now >= next_request) and deadline - now >= 3:
            try:
                nm('device', 'wifi', 'rescan', 'ifname', interface, 'ssid', ap['ssid'],
                   timeout=min(15, int(deadline - now)))
                scan['requested'] = True
                scan['requests'] += 1
                # Leave time for the queued scan and respect NM's scan throttling.
                next_request = time.monotonic() + 10
            except RuntimeError as error:
                if '(scan-busy)' not in str(error):
                    raise
        if scan['requested']:
            # Hex SSIDs remain unambiguous with colons, backslashes and newlines.
            rows = nm('-t', '--escape', 'no', '-f', 'SSID-HEX,BSSID,CHAN',
                      'device', 'wifi', 'list', 'ifname', interface, '--rescan', 'no')
            scan['polls'] += 1
            for row in rows.splitlines():
                ssid, _, rest = row.partition(':')
                bssid, _, channel = rest.rpartition(':')
                if (ssid.lower() == ap['ssid'].encode('utf-8').hex()
                        and bssid.lower() == ap['bssid'].lower() and channel.isdigit()
                        and int(channel) > 0
                        and (int(channel) > 14) == (ap['band'] == '5ghz')):
                    return {**scan, 'status': 'visible',
                            'seconds': round(time.monotonic() - started, 3)}
        time.sleep(0.5)
    scan['seconds'] = round(time.monotonic() - started, 3)
    return scan


def wait_disconnected(interface):
    # USB Wi-Fi can briefly disappear while NetworkManager tears a profile down.
    # A delete/disconnect reply alone does not prove that teardown has settled.
    deadline = time.monotonic() + 10
    while True:
        try:
            if nm('-g', 'GENERAL.CON-UUID', 'device', 'show', interface) in ('', '--'):
                return
        except RuntimeError:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError('Wi-Fi did not settle after restoration')
        time.sleep(0.25)


def cleanup(state_path):
    state_path = Path(state_path)
    if not state_path.exists():
        return
    state = json.loads(state_path.read_text())
    errors = []
    known = set(nm('-g', 'UUID', 'connection', 'show').splitlines())
    for profile in state['profiles']:
        try:
            # Delete by our random UUID, never by a human connection name.
            if profile in known:
                nm('connection', 'delete', 'uuid', profile)
            # Loading may fail before NM knows the UUID. Remove our exact file too.
            Path('/run/NetworkManager/system-connections/fone-wifi-' + profile + '.nmconnection').unlink(missing_ok=True)
        except Exception:
            errors.append('temporary profile removal failed')
    try:
        if state['previous'] and state['previous'] != '--':
            nm('connection', 'up', 'uuid', state['previous'], 'ifname', state['interface'], timeout=95)
        else:
            nm('device', 'disconnect', state['interface'], check=False)
            wait_disconnected(state['interface'])
        if state['radio'] == 'disabled':
            nm('radio', 'wifi', 'off')
        # Explicit activation/disconnect changes this device-level flag too.
        # Older watchdog state files did not save it; never guess their value.
        if 'autoconnect' in state:
            nm('device', 'set', state['interface'], 'autoconnect', state['autoconnect'])
            if nm('-g', 'GENERAL.AUTOCONNECT', 'device', 'show', state['interface']) != state['autoconnect']:
                raise RuntimeError('Wi-Fi autoconnect was not restored')
    except Exception:
        errors.append('original Wi-Fi state restoration failed')
    if errors:
        raise RuntimeError('; '.join(errors))
    state_path.unlink()


def profile_text(ap, interface, profile):
    # SSID as a byte array avoids keyfile syntax injection (including newlines).
    ssid = ';'.join(str(byte) for byte in ap['ssid'].encode('utf-8')) + ';'
    text = (f'[connection]\nid=fone-wifi-{profile}\nuuid={profile}\ntype=wifi\n'
            f'interface-name={interface}\nautoconnect=false\n'
            f'[wifi]\nmode=infrastructure\nssid={ssid}\nbssid={ap["bssid"]}\n'
            f'band={"a" if ap["band"] == "5ghz" else "bg"}\nhidden={str(ap["hidden"]).lower()}\n'
            '[ipv4]\nmethod=auto\nnever-default=true\nignore-auto-dns=true\n'
            '[ipv6]\nmethod=disabled\n')
    if ap['security'] != 'open':
        mode = {'wpa2': 'wpa-psk', 'wpa3': 'sae', 'wpa2-wpa3': 'wpa-psk', 'owe': 'owe'}[ap['security']]
        text += f'[wifi-security]\nkey-mgmt={mode}\n'
        if ap['security'] != 'owe':
            # GLib keyfile escaping; quote characters have no special meaning.
            psk = ap['passphrase'].replace('\\', '\\\\').replace(' ', '\\s')
            text += 'psk=' + psk + '\n'
        if ap['security'] in ('wpa3', 'owe'):
            text += 'pmf=3\n'
        elif ap['security'] == 'wpa2':
            text += 'proto=rsn;\n'
    return text


SESSION = re.compile(r'[0-9a-f]{32}')


def session_root(value):
    # The token names a root-owned directory and a systemd unit: validate before any path.
    if not isinstance(value, str) or not SESSION.fullmatch(value):
        raise RuntimeError('Invalid Wi-Fi session token')
    return Path('/run/fone-wifi-' + value)


def carrier(interface):
    try:
        return Path('/sys/class/net/' + interface + '/carrier').read_text().strip()
    except OSError:
        # The kernel refuses the read while the interface is down or absent.
        return '0'


def device_state(interface):
    try:
        return nm('-g', 'GENERAL.STATE,GENERAL.REASON', 'device', 'show', interface)
    except Exception:
        return 'unavailable'


def observe_link(session):
    """Return the active radio and all IPv4 addresses, including unexpected ones."""
    interface = session['interface']
    seen = {'carrier': carrier(interface), 'active_connection': '', 'bssid': '', 'channel': 0,
            'ssid': '', 'security': '', 'addresses': []}
    try:
        seen['active_connection'] = nm('-g', 'GENERAL.CON-UUID', 'device', 'show', interface)
    except RuntimeError:
        pass
    try:
        rows = nm('-t', '--escape', 'no', '-f', 'IN-USE,BSSID,CHAN,SSID-HEX,SECURITY',
                  'device', 'wifi', 'list', 'ifname', interface, '--rescan', 'no').splitlines()
        row = next((value for value in rows if value.startswith('*:')), '')
        if row:
            channel, ssid, security = row[20:].split(':', 2)
            seen.update(bssid=row[2:19].lower(), channel=int(channel),
                        ssid=bytes.fromhex(ssid).decode('utf-8', errors='replace'),
                        security=security)
    except RuntimeError:
        pass
    try:
        output = command(['ip', '-j', '-4', 'address', 'show', 'dev', interface])
    except RuntimeError:
        # A disappearing interface is an observation while waiting for link loss.
        output = '[]'
    addresses = json.loads(output)
    seen['addresses'] = [value['local'] for device in addresses for value in device.get('addr_info', [])]
    return seen


def connection_observation(session, started, seen=None):
    seen = observe_link(session) if seen is None else seen
    ping = command(['ping', '-I', session['interface'], '-c', '3', '-W', '2', session['gateway']],
                   timeout=12, check=False, returncode=True)
    routes = json.loads(command(['ip', '-j', '-4', 'route', 'show', 'default']))
    security = {'--': 'open', '': 'open', 'WPA2': 'wpa2', 'WPA3': 'wpa3',
                'WPA2 WPA3': 'wpa2-wpa3', 'OWE': 'owe'}.get(seen['security'], seen['security'])
    channel = seen['channel']
    return {'ssid': seen['ssid'], 'security': security,
            'band': ('5ghz' if channel > 14 else '2ghz') if channel else '',
            'bssid': seen['bssid'], 'interface': session['interface'],
            'address': seen['addresses'][0] if seen['addresses'] else '', 'channel': channel,
            'seconds': round(time.monotonic() - started, 3),
            'gateway_ping_exit_code': ping, 'routes_before': session['routes'], 'routes_after': routes}


def load_session(request):
    root = session_root(request.get('session'))
    timeout = request.get('timeout')
    if type(timeout) is not int or not 1 <= timeout <= 120:
        raise RuntimeError('Invalid Wi-Fi wait timeout')
    try:
        session = json.loads((root / 'session.json').read_text())
    except OSError:
        raise RuntimeError('No held Wi-Fi session') from None
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', session['interface']):
        raise RuntimeError('Invalid held Wi-Fi interface')
    return session, timeout


def wait_link(request, expected):
    """Wait for carrier/address readiness; return the last observation on timeout.

    No activation or scan is requested during recovery. The caller checks which
    network returned, its address, gateway traffic and the original route.
    """
    session, timeout = load_session(request)
    started = time.monotonic()
    deadline = started + timeout
    while True:
        seen = observe_link(session)
        now = time.monotonic()
        down = seen['carrier'] != '1'
        ready = down if expected == 'down' else (
            not down and seen['active_connection'] not in ('', '--') and bool(seen['addresses']))
        if ready or now >= deadline:
            result = {'status': 'passed', 'link': 'down' if down else 'up', 'carrier': seen['carrier'],
                      'timed_out': not ready or now > deadline, 'seconds': round(now - started, 3),
                      'device_state': device_state(session['interface']),
                      'active_connection': seen['active_connection']}
            if expected == 'up':
                result['profile'] = session['profile']
                result['connection'] = connection_observation(session, started, seen)
            return result
        time.sleep(0.2 if expected == 'down' else 0.5)


def release(request):
    """Restore the Wi-Fi settings a held run left, then disarm its cleanup timer."""
    token = request.get('session')
    root = session_root(token)
    if not root.exists():
        return {'status': 'passed', 'session': 'absent'}
    state_path = root / 'state.json'
    try:
        state = json.loads(state_path.read_text())
    except OSError:
        raise RuntimeError('Held Wi-Fi session has no saved state') from None
    # A cleanup error raises here: the timer stays armed for an independent retry.
    cleanup(state_path)
    command(['systemctl', 'stop', 'fone-wifi-cleanup-' + token + '.timer'], check=False)
    shutil.rmtree(root)
    return {'status': 'passed', 'session': 'released',
            'restoration': {'connection_uuid': state['previous'], 'radio': state['radio'],
                            'autoconnect': state['autoconnect'],
                            'temporary_profiles_removed': len(state['profiles'])}}


def run(request):
    if os.geteuid() != 0:
        raise RuntimeError('Wi-Fi check requires sudo')
    devices = [line.split(':', 1)[0] for line in nm('-t', '-f', 'DEVICE,TYPE', 'device').splitlines()
               if line.endswith(':wifi')]
    if len(devices) != 1 or not re.fullmatch(r'[a-zA-Z0-9_-]+', devices[0]):
        raise RuntimeError('Expected exactly one managed Wi-Fi interface')
    interface = devices[0]
    if nm('-g', 'GENERAL.NM-MANAGED', 'device', 'show', interface) != 'yes':
        raise RuntimeError('Wi-Fi interface is not managed by NetworkManager')
    gateway = str(ipaddress.ip_address(request['gateway']))
    subnet = ipaddress.ip_network(request['subnet'])
    aps = request['aps']
    if not 1 <= len(aps) <= 8:
        raise RuntimeError('Invalid Wi-Fi scenario length')
    for ap in aps:
        if not re.fullmatch(r'(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}', ap['bssid']):
            raise RuntimeError('Invalid AP BSSID')
    # A held run keeps one connection after it returns; the controller names the session.
    hold = request.get('hold', False)
    if type(hold) is not bool:
        raise RuntimeError('Invalid Wi-Fi hold flag')
    if hold:
        if len(aps) != 1:
            raise RuntimeError('A held Wi-Fi session needs exactly one AP')
        root = session_root(request.get('session'))
        token = request['session']
    else:
        token = uuid.uuid4().hex
        root = Path('/run/fone-wifi-' + token)
    root.mkdir(mode=0o700)
    state_path, watchdog = root / 'state.json', root / 'cleanup.py'
    profiles = [str(uuid.uuid4()) for _ in aps]
    state = {'interface': interface, 'radio': nm('radio', 'wifi'),
             'previous': nm('-g', 'GENERAL.CON-UUID', 'device', 'show', interface),
             'autoconnect': nm('-g', 'GENERAL.AUTOCONNECT', 'device', 'show', interface),
             'profiles': profiles}
    if state['autoconnect'] not in ('yes', 'no'):
        raise RuntimeError('Could not save Wi-Fi autoconnect state')
    state_path.write_text(json.dumps(state))
    watchdog.write_bytes(Path(__file__).read_bytes())
    unit = 'fone-wifi-cleanup-' + token
    timer_armed = False
    held = False
    before_routes = command(['ip', '-j', '-4', 'route', 'show', 'default'])
    results = []
    scans = []
    stage = 'arming cleanup'
    pending = None
    try:
        # Timer is armed before enabling Wi-Fi or loading credentials.
        command(['systemd-run', '--quiet', '--unit=' + unit, '--on-active=300s',
                 '--timer-property=AccuracySec=1s', sys.executable, str(watchdog),
                 '--cleanup', str(state_path)])
        timer_armed = True
        nm('radio', 'wifi', 'on')
        for index, (ap, profile) in enumerate(zip(aps, profiles), 1):
            stage = f'connection {index}: loading profile'
            path = Path('/run/NetworkManager/system-connections/fone-wifi-' + profile + '.nmconnection')
            # A systemd cleanup also deletes these profiles if the test disappears.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as stream:
                stream.write(profile_text(ap, interface, profile))
            started = time.monotonic()
            nm('connection', 'load', str(path))
            stage = f'connection {index}: directed SSID scan'
            scans.append(directed_scan(interface, ap))
            stage = f'connection {index}: activation and DHCP'
            nm('connection', 'up', 'uuid', profile, 'ifname', interface, timeout=95)
            stage = f'connection {index}: observe the active radio, address, gateway and route'
            results.append(connection_observation(
                {'interface': interface, 'gateway': gateway, 'routes': json.loads(before_routes)}, started))
        if hold:
            # Rejoining after an outage is NetworkManager's job, not ours: no activation
            # command follows. The change is in memory only and dies with the profile.
            stage = 'enabling autoconnect'
            nm('connection', 'modify', '--temporary', 'uuid', profiles[0],
               'connection.autoconnect', 'yes', 'connection.autoconnect-retries', '0')
            if nm('-g', 'connection.autoconnect', 'connection', 'show', 'uuid', profiles[0]) != 'yes':
                raise RuntimeError('Temporary Wi-Fi profile did not accept autoconnect')
            # Never the passphrase: later modes read this file and report from it.
            session = {'interface': interface, 'profile': profiles[0], 'ssid': aps[0]['ssid'],
                       'security': aps[0]['security'], 'band': aps[0]['band'], 'bssid': aps[0]['bssid'],
                       'gateway': gateway, 'subnet': str(subnet), 'routes': json.loads(before_routes)}
            (root / 'session.json').write_text(json.dumps(session))
            held = True
            # The armed timer restores everything if --release never arrives.
            return {'status': 'held', 'session': token, 'connections': results, 'scans': scans}
        # This value reaches stdout only after the finally block restores state.
        return {'status': 'passed', 'connections': results, 'scans': scans,
                'restoration': {'connection_uuid': state['previous'],
                                'radio': state['radio'], 'autoconnect': state['autoconnect'],
                                'temporary_profiles_removed': len(profiles)}}
    except Exception as error:
        diagnostics = {'stage': stage, 'completed_connections': results, 'scans': scans}
        if isinstance(error, WifiFailure):
            diagnostics.update(error.diagnostics)
        try:
            diagnostics['device_state'] = nm('-g', 'GENERAL.STATE,GENERAL.REASON',
                                              'device', 'show', interface)
        except Exception:
            diagnostics['device_state'] = 'unavailable'
        pending = WifiFailure(stage + ': ' + str(error), diagnostics)
        raise pending from None
    finally:
        # Stop the timer only after successful cleanup. If restoration fails it
        # remains armed and gets an independent retry after this SSH exits.
        if not held:
            try:
                cleanup(state_path)
                if timer_armed:
                    command(['systemctl', 'stop', unit + '.timer'], check=False)
                shutil.rmtree(root)
            except Exception as error:
                if pending is None:
                    raise
                message = 'Wi-Fi cleanup failed: ' + str(error)
                pending.add_note(message)
                pending.diagnostics.setdefault('cleanup_errors', []).append(message)


MODES = {'--wait-down': lambda request: wait_link(request, 'down'),
         '--wait-up': lambda request: wait_link(request, 'up'),
         '--release': release}


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--cleanup':
        cleanup(sys.argv[2])
        shutil.rmtree(Path(sys.argv[2]).parent, ignore_errors=True)
        return 0
    handler = MODES[sys.argv[1]] if len(sys.argv) == 2 and sys.argv[1] in MODES else run
    try:
        result = handler(json.load(sys.stdin))
    except Exception as error:
        # Only our fixed exceptions escape command(); do not dump traceback/args.
        result = {'status': 'failed', 'error': type(error).__name__ + ': ' + str(error)}
        if isinstance(error, WifiFailure):
            result['diagnostics'] = error.diagnostics
    print(json.dumps(result))
    return 0 if result['status'] in ('passed', 'held') else 1


if __name__ == '__main__':
    raise SystemExit(main())
