"""Locate a shipped profile increment for the rootfs already on the DUT."""
import re

from fone_testing.platforms.linux.remote.profiles import Profile
from fone_testing.infrastructure.builds.candidates import (
    ARTIFACTS, REVISION, Client, file_map, properties, require, successful_build,
)


def media_stock_pack(build, client=None):
    return profile_stock_pack(Profile.MEDIA_BOX, build, client)


def profile_stock_pack(kind: Profile, build, client=None):
    require(kind is Profile.MEDIA_BOX or kind is Profile.ROUTER, 'Unsupported incremental stock profile')
    require(re.fullmatch(r'[0-9]{1,9}', build), 'Invalid stock rootfs build')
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
            'Profile stock manifest does not match the booted build')
    name = kind.pack_name(build)
    pack = file_map(manifest['files']).get(name)
    require(pack is not None and pack['size'] <= 512 * 1024**2, 'Missing or oversized profile stock pack')
    return {'url': base + name, 'sha256': pack['sha256'], 'size': pack['size']}
