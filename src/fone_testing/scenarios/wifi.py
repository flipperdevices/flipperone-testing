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


def command(argv, timeout=15, *, check=True):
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
    return proc.stdout.strip()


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
    raise WifiFailure('Requested Wi-Fi SSID/BSSID/band did not appear within 20 seconds',
                      {'scan': scan})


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
    """Association facts of the held profile; each unreadable fact stays empty."""
    interface = session['interface']
    seen = {'carrier': carrier(interface), 'active_connection': '', 'bssid': '', 'channel': 0, 'addresses': []}
    try:
        seen['active_connection'] = nm('-g', 'GENERAL.CON-UUID', 'device', 'show', interface)
    except RuntimeError:
        pass
    try:
        rows = nm('-t', '--escape', 'no', '-f', 'IN-USE,BSSID,CHAN',
                  'device', 'wifi', 'list', 'ifname', interface, '--rescan', 'no').splitlines()
        row = next((value for value in rows if value.startswith('*:')), '')
        if row and row[20:].isdigit():
            seen['bssid'], seen['channel'] = row[2:19].lower(), int(row[20:])
    except RuntimeError:
        pass
    try:
        subnet = ipaddress.ip_network(session['subnet'])
        addresses = json.loads(command(['ip', '-j', '-4', 'address', 'show', 'dev', interface]))
        seen['addresses'] = [value['local'] for device in addresses for value in device.get('addr_info', [])
                             if ipaddress.ip_address(value['local']) in subnet]
    except (RuntimeError, ValueError):
        pass
    return seen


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
    """Observe the held link go down or come back; never activates a connection."""
    session, timeout = load_session(request)
    interface = session['interface']
    started = time.monotonic()
    deadline = started + timeout
    # An observation counts only if it completes inside the window; a later one is a timeout.
    if expected == 'down':
        while True:
            value = carrier(interface)
            now = time.monotonic()
            if value != '1' and now <= deadline:
                return {'link': 'down', 'carrier': value,
                        'seconds': round(now - started, 3), 'device_state': device_state(interface)}
            if now >= deadline:
                seen = observe_link(session)
                raise WifiFailure(f'Wi-Fi link stayed up for {timeout} seconds after the access point was disabled',
                                  {'carrier': seen['carrier'], 'active_connection': seen['active_connection'],
                                   'bssid': seen['bssid'], 'device_state': device_state(interface)})
            time.sleep(0.2)
    subnet = ipaddress.ip_network(session['subnet'])
    gateway = str(ipaddress.ip_address(session['gateway']))
    requests = 0
    next_scan = started + 10
    while True:
        seen = observe_link(session)
        now = time.monotonic()
        if (now <= deadline and seen['carrier'] == '1' and seen['active_connection'] == session['profile']
                and seen['bssid'] == session['bssid'].lower() and seen['channel'] > 0
                and (seen['channel'] > 14) == (session['band'] == '5ghz') and seen['addresses']):
            break
        if now >= deadline:
            raise WifiFailure(f'Wi-Fi did not rejoin the same network within {timeout} seconds',
                              {'carrier': seen['carrier'], 'active_connection': seen['active_connection'],
                               'bssid': seen['bssid'], 'channel': seen['channel'],
                               'device_state': device_state(interface), 'rescan_requests': requests})
        if now >= next_scan:
            # The same directed scan request as directed_scan(); a refused request is not fatal.
            requests += 1
            next_scan = now + 10
            try:
                nm('device', 'wifi', 'rescan', 'ifname', interface, 'ssid', session['ssid'],
                   timeout=max(3, min(15, int(deadline - now))))
            except RuntimeError:
                pass
        time.sleep(0.5)
    seconds = round(now - started, 3)
    # Association alone is not recovery: traffic must pass and the management route must stay.
    # These two checks have their own bounds and run after the rejoin window.
    try:
        command(['ping', '-I', interface, '-c', '3', '-W', '2', gateway], timeout=12)
    except RuntimeError:
        raise WifiFailure('Wi-Fi rejoined but the gateway did not answer ICMP on ' + interface,
                          {'bssid': seen['bssid'], 'device_state': device_state(interface)}) from None
    if json.loads(command(['ip', '-j', '-4', 'route', 'show', 'default'])) != session['routes']:
        raise WifiFailure('Wi-Fi changed the default route after rejoining', {'bssid': seen['bssid']})
    return {'link': 'up', 'seconds': seconds, 'rescan_requests': requests,
            'connection': {'ssid': session['ssid'], 'security': session['security'], 'band': session['band'],
                           'bssid': session['bssid'], 'interface': interface, 'address': seen['addresses'][0],
                           'channel': seen['channel'], 'seconds': seconds, 'gateway_ping': 'passed',
                           'default_route_unchanged': True}}


def release(request):
    """Restore the Wi-Fi settings a held run left, then disarm its cleanup timer."""
    token = request.get('session')
    root = session_root(token)
    if not root.exists():
        return {'session': 'absent'}
    state_path = root / 'state.json'
    try:
        state = json.loads(state_path.read_text())
    except OSError:
        raise RuntimeError('Held Wi-Fi session has no saved state') from None
    # A cleanup error raises here: the timer stays armed for an independent retry.
    cleanup(state_path)
    command(['systemctl', 'stop', 'fone-wifi-cleanup-' + token + '.timer'], check=False)
    shutil.rmtree(root)
    return {'session': 'released',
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
            stage = f'connection {index}: BSSID and band'
            active = nm('-g', 'GENERAL.CON-UUID', 'device', 'show', interface)
            if active != profile:
                raise RuntimeError('Unexpected active Wi-Fi connection')
            rows = nm('-t', '--escape', 'no', '-f', 'IN-USE,BSSID,CHAN',
                      'device', 'wifi', 'list', 'ifname', interface, '--rescan', 'no').splitlines()
            row = next((value for value in rows if value.startswith('*:')), '')
            if row[2:19].lower() != ap['bssid'].lower():
                raise RuntimeError('Associated to an unexpected BSSID')
            channel = int(row[20:])
            if (ap['band'] == '5ghz') != (channel > 14):
                raise RuntimeError('Associated on an unexpected Wi-Fi band')
            addresses = json.loads(command(['ip', '-j', '-4', 'address', 'show', 'dev', interface]))
            assigned = [value['local'] for device in addresses for value in device.get('addr_info', [])
                        if ipaddress.ip_address(value['local']) in subnet]
            if not assigned:
                raise RuntimeError('No DHCP address in the isolated Wi-Fi subnet')
            # Binding the interface prevents a false pass through Ethernet.
            stage = f'connection {index}: gateway ICMP'
            command(['ping', '-I', interface, '-c', '3', '-W', '2', gateway], timeout=12)
            stage = f'connection {index}: default route'
            if json.loads(command(['ip', '-j', '-4', 'route', 'show', 'default'])) != json.loads(before_routes):
                raise RuntimeError('Wi-Fi changed the default route')
            results.append({'ssid': ap['ssid'], 'security': ap['security'], 'band': ap['band'],
                            'bssid': ap['bssid'], 'interface': interface, 'address': assigned[0],
                            'channel': channel, 'seconds': round(time.monotonic() - started, 3),
                            'gateway_ping': 'passed', 'default_route_unchanged': True})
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
            return dict(held=True, session=token, connections=results, scans=scans)
        # This value reaches stdout only after the finally block restores state.
        return {'connections': results, 'scans': scans,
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
        raise WifiFailure(stage + ': ' + str(error), diagnostics) from None
    finally:
        # Stop the timer only after successful cleanup. If restoration fails it
        # remains armed and gets an independent retry after this SSH exits.
        if not held:
            cleanup(state_path)
            if timer_armed:
                command(['systemctl', 'stop', unit + '.timer'], check=False)
            shutil.rmtree(root)


# The action is the only argument; the request is on stdin.
MODES = {'join': lambda request: run(request),
         'wait-down': lambda request: wait_link(request, 'down'),
         'wait-up': lambda request: wait_link(request, 'up'),
         'release': lambda request: release(request)}


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--cleanup':
        cleanup(sys.argv[2])
        shutil.rmtree(Path(sys.argv[2]).parent, ignore_errors=True)
        return 0
    # The reply envelope: a held join is passed with value.held; a failure keeps its diagnostics.
    reply = {'status': 'failed', 'value': None, 'error': None, 'diagnostics': {}, 'steps': []}
    if len(sys.argv) != 2 or sys.argv[1] not in MODES:
        # Never a join by default: an unknown call touches nothing.
        reply.update(error='Unexpected Wi-Fi scenario arguments', error_code='refused')
        code = 2
    else:
        try:
            reply.update(status='passed', value=MODES[sys.argv[1]](json.load(sys.stdin)))
            code = 0
        except Exception as error:
            # Only our fixed exceptions escape command(); do not dump traceback/args.
            reply['error'] = type(error).__name__ + ': ' + str(error)
            if isinstance(error, WifiFailure):
                reply['diagnostics'] = error.diagnostics
            code = 1
    print(json.dumps(reply), flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
