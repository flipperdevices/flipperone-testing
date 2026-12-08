"""Read-only Linux device inventory; executed on the DUT using Python's stdlib."""

import json
from pathlib import Path
import re
import subprocess
import os
import stat
import time


def read(path):
    try:
        return path.read_text().strip().replace('\x00', '\n').strip()
    except OSError:
        return None


def driver(path):
    link = path / 'driver'
    return link.resolve().name if link.exists() else None


def identity(path):
    return {
        'path': str(path.resolve()),
        'driver': driver(path),
        'compatible': (read(path / 'of_node/compatible') or '').splitlines(),
    }


def led(path):
    result = {'name': path.name, 'driver': driver(path / 'device'), 'colors': [],
              'reader_uid': os.geteuid()}
    attribute = path / 'multi_index'
    if not attribute.exists():
        return result
    try:
        info = attribute.stat()
        result['attribute_mode'] = oct(stat.S_IMODE(info.st_mode))
        result['attribute_uid'] = info.st_uid
        result['attribute_gid'] = info.st_gid
        result['colors'] = attribute.read_text().strip().split()
    except OSError as error:
        result['read_error'] = {'errno': error.errno, 'message': error.strerror}
    return result


def integer(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def platform_device(compatible):
    return next((p for p in sorted(Path('/sys/bus/platform/devices').glob('*'))
                 if compatible in (read(p / 'of_node/compatible') or '').splitlines()), None)


def mcu_functions():
    for client in sorted(Path('/sys/bus/i2c/devices').glob('*')):
        if 'flipper,one-mcu' in (read(client / 'of_node/compatible') or '').splitlines():
            return [{'name': cell.name.split('.')[0], 'driver': driver(cell)}
                    for cell in sorted(client.glob('flipper-one-*'))]
    return []


def ufs_health():
    controller = platform_device('rockchip,rk3576-ufshc')
    if controller is None:
        return None
    fields = {
        'manufacturer': 'string_descriptors/manufacturer_name',
        'product': 'string_descriptors/product_name',
        'specification_version': 'device_descriptor/specification_version',
        'pre_eol_info': 'health_descriptor/eol_info',
        'life_time_estimation_a': 'health_descriptor/life_time_estimation_a',
        'life_time_estimation_b': 'health_descriptor/life_time_estimation_b',
        'raw_device_capacity': 'geometry_descriptor/raw_device_capacity',
    }
    return {'controller': identity(controller), **{name: read(controller / path) for name, path in fields.items()}}


def usb_id(path):
    for parent in (path.resolve(), *path.resolve().parents):
        vendor, product = read(parent / 'idVendor'), read(parent / 'idProduct')
        if vendor and product:
            return f'{vendor}:{product}'
    return None


def command(argv):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        return {'returncode': result.returncode, 'stdout': result.stdout.strip(), 'stderr': result.stderr.strip()}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'error': str(error)}


def collect():
    addresses = command(['ip', '-j', 'address', 'show'])
    try:
        addresses_by_name = {row['ifname']: row.get('addr_info', [])
                             for row in json.loads(addresses.get('stdout', '[]'))}
    except (ValueError, KeyError):
        addresses_by_name = {}
    sound = []
    for card in sorted(Path('/sys/class/sound').glob('card[0-9]*')):
        index = card.name.removeprefix('card')
        sound.append({
            **identity(card / 'device'), 'id': read(card / 'id'),
            'control': Path(f'/dev/snd/controlC{index}').is_char_device(),
            'playback': [p.name for p in Path('/dev/snd').glob(f'pcmC{index}D*p') if p.is_char_device()],
            'capture': [p.name for p in Path('/dev/snd').glob(f'pcmC{index}D*c') if p.is_char_device()],
        })

    drm = []
    for node in sorted(Path('/sys/class/drm').glob('*')):
        if not re.fullmatch(r'card\d+|renderD\d+', node.name):
            continue
        drm.append({
            **identity(node / 'device'), 'name': node.name,
            'devnode': (Path('/dev/dri') / node.name).is_char_device(),
            'connectors': [{'name': p.name, 'status': read(p / 'status'),
                            'modes': (read(p / 'modes') or '').splitlines()}
                           for p in sorted(node.glob(node.name + '-*'))],
        })

    net = []
    for node in sorted(Path('/sys/class/net').glob('*')):
        device = node / 'device'
        net.append({
            **identity(device), 'name': node.name, 'usb_id': usb_id(device),
            'of_path': str((device / 'of_node').resolve()).removeprefix('/sys/firmware/devicetree/base'),
            'phy_driver': driver(node / 'phydev'),
            'phy80211': str((node / 'phy80211').resolve()) if (node / 'phy80211').exists() else None,
            'operstate': read(node / 'operstate'), 'carrier': read(node / 'carrier'),
            'addresses': addresses_by_name.get(node.name, []),
        })

    blocks = []
    for node in sorted(Path('/sys/class/block').glob('*')):
        if (node / 'partition').exists():
            continue
        controller = next((p for p in node.resolve().parents
                           if 'rockchip,rk3576-ufshc' in (read(p / 'of_node/compatible') or '').splitlines()), None)
        if controller:
            blocks.append({'name': node.name, 'controller': identity(controller),
                           'size': read(node / 'size'), 'state': read(node / 'device/state'),
                           'devnode': (Path('/dev') / node.name).is_block_device()})

    return {
        'model': read(Path('/proc/device-tree/model')),
        'cpu': [{'name': p.name, 'online': (read(p / 'online') or '1') == '1'}
                for p in sorted(Path('/sys/devices/system/cpu').glob('cpu[0-9]*'))
                if re.fullmatch(r'cpu[0-9]+', p.name)],
        'cpu_online': read(Path('/sys/devices/system/cpu/online')),
        'cpufreq': [{'name': p.name, 'cpus': read(p / 'related_cpus'), 'driver': read(p / 'scaling_driver'),
                     'max_khz': integer(read(p / 'cpuinfo_max_freq')), 'min_khz': integer(read(p / 'cpuinfo_min_freq'))}
                    for p in sorted(Path('/sys/devices/system/cpu/cpufreq').glob('policy[0-9]*'))],
        'thermal': [{'name': p.name, 'type': read(p / 'type'), 'temp': integer(read(p / 'temp'))}
                    for p in sorted(Path('/sys/class/thermal').glob('thermal_zone[0-9]*'))],
        'meminfo': {row.split(':', 1)[0]: row.split(':', 1)[1].strip()
                    for row in (read(Path('/proc/meminfo')) or '').splitlines() if ':' in row},
        'power_supply': [{'name': p.name, 'driver': driver(p / 'device'), **{field: read(p / field) for field in
                          ('type', 'status', 'capacity', 'voltage_now', 'online', 'temp', 'present', 'health')}}
                         for p in sorted(Path('/sys/class/power_supply').glob('*'))],
        'system_state': command(['systemctl', 'is-system-running']),
        'network_addresses': addresses,
        'usb_gadgets': [{'name': p.name, 'vendor': read(p / 'idVendor'), 'product': read(p / 'idProduct'),
                        'udc': read(p / 'UDC'),
                        'serials': [value for item in p.glob('strings/*/serialnumber') if (value := read(item))]}
                       for p in sorted(Path('/sys/kernel/config/usb_gadget').glob('*'))],
        'alsa_cards': read(Path('/proc/asound/cards')),
        'alsa_pcm': read(Path('/proc/asound/pcm')),
        'sound': sound, 'drm': drm, 'net': net, 'ufs': blocks, 'ufs_health': ufs_health(),
        'ethernet_aliases': {name: read(Path('/proc/device-tree/aliases') / name)
                             for name in ('ethernet0', 'ethernet1')},
        'i2c': [{**identity(p), 'name': p.name} for p in sorted(Path('/sys/bus/i2c/devices').glob('*'))
                if re.fullmatch(r'\d+-[0-9a-f]{4}', p.name)],
        'mcu_functions': mcu_functions(),
        'usb': [{'name': p.name, 'driver': driver(p), 'usb_id': f"{read(p / 'idVendor')}:{read(p / 'idProduct')}",
                 'speed': read(p / 'speed'), 'product': read(p / 'product')}
                for p in sorted(Path('/sys/bus/usb/devices').glob('[0-9]*')) if (p / 'idVendor').exists()],
        'typec': [{**identity(p / 'device'), 'name': p.name,
                   'partner': (p.parent / f'{p.name}-partner').exists()}
                  for p in sorted(Path('/sys/class/typec').glob('port[0-9]*')) if re.fullmatch(r'port\d+', p.name)],
        'wifi': [{**identity(p / 'device'), 'phy': str(p.resolve()), 'usb_id': usb_id(p / 'device')}
                 for p in sorted(Path('/sys/class/ieee80211').glob('*'))],
        'bluetooth': [{**identity(p / 'device'), 'name': p.name, 'usb_id': usb_id(p / 'device')}
                      for p in sorted(Path('/sys/class/bluetooth').glob('hci[0-9]*'))],
        'input': [{**identity(p / 'device'), 'name': read(p / 'name'),
                   'events': [e.name for e in p.glob('event*') if (Path('/dev/input') / e.name).is_char_device()]}
                  for p in sorted(Path('/sys/class/input').glob('input[0-9]*'))],
        'rtc': [{**identity(p / 'device'), 'name': p.name, 'date': read(p / 'date'),
                 'devnode': (Path('/dev') / p.name).is_char_device(),
                 'since_epoch': integer(read(p / 'since_epoch')), 'system_epoch': int(time.time())}
                for p in sorted(Path('/sys/class/rtc').glob('rtc[0-9]*'))],
        'leds': [led(p) for p in sorted(Path('/sys/class/leds').glob('*'))],
    }


def diagnostics():
    # A diagnostic permission failure must not hide the device-specific assertions.
    results = {}
    for name, command in {
        'dmesg': ['sudo', '-n', 'dmesg', '--color=never'],
        'devices_deferred': ['sudo', '-n', 'cat', '/sys/kernel/debug/devices_deferred'],
    }.items():
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)
            results[name] = {'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}
        except (OSError, subprocess.TimeoutExpired) as error:
            results[name] = {'error': str(error)}
    return results


if __name__ == '__main__':
    print(json.dumps({'devices': collect(), 'diagnostics': diagnostics()}))
