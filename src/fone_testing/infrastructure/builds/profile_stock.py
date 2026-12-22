"""Resolve published rootfs artifacts by Buildbot build number."""
import re

from fone_testing.platforms.linux.remote.profiles import Profile
from fone_testing.infrastructure.builds.candidates import (
    ARTIFACTS, BUILDBOT, Client, file_map, one, require, rootfs_directory, successful_build,
)


def media_stock_pack(build, client=None):
    return profile_stock_pack(Profile.MEDIA_BOX, build, client)


def published_rootfs(build, client=None):
    require(re.fullmatch(r'[0-9]{1,9}', build), 'Invalid stock rootfs build')
    client = client or Client()
    number = int(build)
    rootfs = successful_build(client, 11, number)
    steps = client.json(f"{BUILDBOT}/builds/{rootfs['buildid']}/steps")['steps']
    index = one((link['url'] for step in steps if step['name'] == 'artifact-index-url'
                 for link in step['urls']), 'published rootfs index')
    require(index.startswith(ARTIFACTS) and index.endswith('/index.html'), 'Invalid rootfs index URL')
    base = rootfs_directory(index.removeprefix(ARTIFACTS).removesuffix('/index.html'))
    manifest = client.json(base + 'manifest.json')
    require(manifest['build']['builder'] == 'rootfs' and manifest['build']['number'] == number,
            'Profile stock manifest does not match the booted build')
    return base, manifest


def profile_stock_pack(kind: Profile, build, client=None):
    require(kind is Profile.MEDIA_BOX or kind is Profile.ROUTER, 'Unsupported incremental stock profile')
    base, manifest = published_rootfs(build, client)
    name = kind.pack_name(build)
    pack = file_map(manifest['files']).get(name)
    require(pack is not None and pack['size'] <= 512 * 1024**2, 'Missing or oversized profile stock pack')
    return {'url': base + name, 'sha256': pack['sha256'], 'size': pack['size']}
