"""Pin an older published release rootfs for the real user update cases."""
import re
from urllib.error import HTTPError

from fone_testing.platforms.linux.remote.profiles import Profile

from fone_testing.infrastructure.builds.candidates import (
    BUILDBOT, RELEASE_CANDIDATE, Client, require, resolve,
)


def release_source(target, client=None):
    require(isinstance(target, str) and re.fullmatch(r'[1-9][0-9]*', target),
            'User update target must be a numeric rootfs build')
    client = client or Client()
    # Browse release bundles in publication order. RC qualification can itself
    # target the newest release, so continue until an older rootfs is found.
    for offset in range(0, 1000, 100):
        page = client.json(f'{BUILDBOT}/builders/14/builds?limit=100&order=-number'
                           f'&property=bundle_channel&offset={offset}')['builds']
        for build in page:
            channel = build.get('properties', {}).get('bundle_channel', [None])[0]
            if not (build.get('complete') is True and build.get('results') == 0
                    and channel == RELEASE_CANDIDATE):
                continue
            try:
                _, provenance = resolve(client, build['number'], channel=RELEASE_CANDIDATE)
            except HTTPError as error:
                # Buildbot retains successful builds after retired artifacts
                # disappear. Skip only explicit 404s, never auth/network errors
                # or an incoherent manifest from an available release.
                if error.code == 404:
                    continue
                raise
            source = provenance['rootfs']['build_id']
            if int(source) < int(target):
                require(provenance['rootfs']['profile'] == Profile.DESKTOP.canonical,
                        f'Release {source} has no {Profile.DESKTOP} stock. '
                        'Set FO_TEST_LINUX_UPDATE_SOURCE_BUILD to an older compatible build.')
                return {'source': source, 'target': target,
                        'release_bundle': build['number'],
                        'rootfs_manifest_url': provenance['rootfs']['manifest_url'],
                        'metadata_sha256': provenance['metadata_sha256']}
        if len(page) < 100:
            break
    raise ValueError('No published release rootfs older than target ' + target
                     + '; set FO_TEST_LINUX_UPDATE_SOURCE_BUILD explicitly')
