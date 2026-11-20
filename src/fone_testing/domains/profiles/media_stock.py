"""Locate the shipped MediaBox increment for the rootfs already on the DUT."""
import re

from fone_testing.domains.firmware.candidates import (
    ARTIFACTS, REVISION, Client, file_map, properties, require, successful_build,
)


def media_stock_pack(build, client=None):
    require(re.fullmatch(r'[0-9]{1,9}', build), 'Invalid MediaBox rootfs build')
    client = client or Client()
    number = int(build)
    rootfs = successful_build(client, 11, number)
    revisions = properties(client, rootfs['buildid'])['got_revision']
    parts = (('tests', 'tests'), ('scripts', 'buildscripts'), ('linux-mainline', 'linux-mainline'),
             ('linux-bsp', 'linux-bsp'), ('btrfs', 'btrfs-tools'), ('menu', 'flipctl'))
    require(all(REVISION.fullmatch(revisions.get(source, '')) for _, source in parts),
            'Rootfs build has incomplete source revisions')
    base = ARTIFACTS + 'rootfs/' + '__'.join(f'{key}={revisions[source]}' for key, source in parts) + '/'
    manifest = client.json(base + 'manifest.json')
    require(manifest['build']['builder'] == 'rootfs' and manifest['build']['number'] == number,
            'MediaBox stock manifest does not match the booted build')
    name = f'TV-Media-Box_{build}_stock_inc_pack.zst'
    pack = file_map(manifest['files']).get(name)
    require(pack is not None and pack['size'] <= 512 * 1024**2, 'Missing or oversized MediaBox stock pack')
    return {'url': base + name, 'sha256': pack['sha256'], 'size': pack['size']}
