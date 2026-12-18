"""Pinned MCU firmware preparation and strict, finite MCU CLI checks."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError

FIRMWARE_NAME = 'flipperone-mcu-firmware.uf2'
MAX_UF2_BYTES = 32 * 1024**2
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def artifact_keys(revision, ref):
    """New publications include their exact ref. Only dev also had unqualified keys."""
    key = f'mcu-firmware/mcu={revision}'
    qualified = f'{key}__ref={ref}'
    return (qualified, key) if ref == 'dev' else (qualified,)


def resolve_revision(client, revision, *, bundled=None, ref='dev', key=None):
    """Resolve the bundle's exact publication or a standalone dev revision."""
    from fone_testing.infrastructure.builds.candidates import (
        ARTIFACTS, REVISION, file_map, mcu_publication_ref, source_map, successful_build,
    )
    require(REVISION.fullmatch(revision), 'Expected a full MCU revision')
    keys = artifact_keys(revision, ref)
    if key is not None:
        require(key in keys, 'MCU artifact identity mismatch')
        keys = (key,)
    for key in keys:
        url = ARTIFACTS + key + '/manifest.json'
        try:
            manifest = client.json(url)
            break
        except HTTPError as error:
            if error.code != 404 or key == keys[-1]:
                raise
    stamps = source_map(manifest['sourcestamps'])
    require(stamps['mcu-firmware']['revision'] == revision, 'MCU source revision mismatch')
    require(mcu_publication_ref(stamps['mcu-firmware']['branch']) == ref, 'MCU publication ref mismatch')
    require(manifest['build']['builder'] == 'mcu-firmware', 'Unexpected MCU builder')
    build = successful_build(client, 12, manifest['build']['number'])
    files = file_map(manifest['files'])
    firmware = files['f2/' + FIRMWARE_NAME]
    elf = files['f2/flipperone-mcu-firmware.elf']
    if bundled is not None:
        require(all(firmware[k] == bundled[k] for k in ('sha256', 'size')), 'MCU bundle/checksum mismatch')
    return {'revision': revision, 'branch': ref, 'target': '2', 'manifest_url': url,
            'build': build, 'sourcestamps': manifest['sourcestamps'],
            'symbols': {'url': ARTIFACTS + key + '/' + elf['path'],
                        'sha256': elf['sha256'], 'size_bytes': elf['size']},
            'firmware': {'url': ARTIFACTS + key + '/' + firmware['path'],
                         'sha256': firmware['sha256'], 'size_bytes': firmware['size']}}


def resolve_metadata(client, bundle_manifest, sources, ref):
    from fone_testing.infrastructure.builds.candidates import file_map, one
    revision = sources['mcu-firmware']['revision']
    item = one((v for v in bundle_manifest['items'] if v['name'] == 'mcu-firmware'), 'MCU bundle item')
    require(item['builder'] == 'mcu-firmware' and isinstance(item['artifact_key'], str),
            'Unexpected MCU artifact builder or key')
    bundled = file_map(bundle_manifest['files'])['mcu/f2/' + FIRMWARE_NAME]
    return resolve_revision(client, revision, bundled=bundled, ref=ref, key=item['artifact_key'])


def validate_metadata(value, revision, ref='dev'):
    from fone_testing.infrastructure.builds.candidates import ARTIFACTS, REVISION, SHA256
    require(REVISION.fullmatch(revision) and value['revision'] == revision
            and value['branch'] == ref and value['target'] == '2', 'Invalid selected MCU identity')
    bases = [ARTIFACTS + key for key in artifact_keys(revision, ref)]
    base = next((base for base in bases if value['manifest_url'] == base + '/manifest.json'), None)
    require(base and value['firmware']['url'] == base + '/f2/' + FIRMWARE_NAME,
            'Invalid MCU artifact URL')
    build = value['build']
    require(build['builderid'] == 12 and build['complete'] is True and build['results'] == 0,
            'MCU build is not successful')
    firmware = value['firmware']
    if 'symbols' in value:
        elf = value['symbols']
        require(elf['url'] == base + '/f2/flipperone-mcu-firmware.elf'
                and type(elf['size_bytes']) is int and 0 < elf['size_bytes'] <= 64 * 1024**2
                and SHA256.fullmatch(elf['sha256']), 'Invalid MCU symbols constraints')
    require(type(firmware['size_bytes']) is int and 0 < firmware['size_bytes'] <= MAX_UF2_BYTES
            and SHA256.fullmatch(firmware['sha256']), 'Invalid MCU firmware constraints')


def candidate_spec(value):
    image = value['image']
    require(image['sha256'] == value['firmware']['sha256']
            and image['size_bytes'] == value['firmware']['size_bytes']
            and image['filename'] == FIRMWARE_NAME, 'MCU image differs from the selected firmware')
    runtime_commit = image['runtime_commit']
    require(re.fullmatch(r'[0-9a-f]{7,40}', runtime_commit)
            and value['revision'].startswith(runtime_commit), 'MCU runtime commit is not a source prefix')
    spec = {'format': 'uf2', 'sha256': image['sha256'], 'expect': {
        'rp2350_firmware_commit': runtime_commit, 'rp2350_firmware_commit_dirty': 'false',
        'rp2350_firmware_target': '2'}}
    if 'symbols' in value:
        spec['symbols'] = {'sha256': value['symbols']['sha256'], 'revision': value['revision'], 'target': value['target']}
    return spec


def runtime_commit(image, revision):
    """Read the SHA the image embeds for the source revision.

    Builders abbreviate git SHAs differently, and the compiler may store the
    commit as the tail of a longer literal when the build name ends with it
    (CI names images branch-date-commit), so a match is bounded by
    non-hexadecimal characters rather than by NUL terminators. The full source
    revision remains pinned and every distinct value found must be a prefix of
    it; missing or ambiguous values fail. Exclude UF2 headers and padding
    before matching, because a literal may span multiple payload pages.
    """
    payload = b''.join(image[i+32:i+288] for i in range(0, len(image), 512))
    values = {v.decode('ascii')
              for v in re.findall(rb'(?<![0-9a-f])([0-9a-f]{7,40})(?![0-9a-f])', payload)
              if revision.startswith(v.decode('ascii'))}
    require(len(values) == 1, 'Missing or ambiguous embedded MCU commit')
    return values.pop()


def download_image(value, output, *, open_url):
    def fetch(spec, limit):
        require(0 < spec['size_bytes'] <= limit, 'Invalid MCU artifact size')
        with open_url(spec['url']) as response:
            data = response.read(spec['size_bytes'] + 1)
        require(len(data) == spec['size_bytes'] and hashlib.sha256(data).hexdigest() == spec['sha256'],
                'MCU artifact size/SHA-256 mismatch')
        return data

    image = fetch(value['firmware'], MAX_UF2_BYTES)
    symbols = fetch(value['symbols'], 64 * 1024**2) if 'symbols' in value else None
    require(symbols is None or symbols[:4] == b'\x7fELF', 'MCU symbols artifact is not ELF')
    return save_image(value, output, image, symbols=symbols)


def save_image(value, output, image, *, symbols=None, declared_commit=None):
    """Keep the original verified UF2 and pin the commit reported at runtime."""
    output = Path(output)
    firmware = value['firmware']
    image_spec = {'sha256': firmware['sha256'], 'size_bytes': len(image),
                  'filename': FIRMWARE_NAME, 'verified_local': True,
                  'runtime_commit': runtime_commit(image, value['revision'])
                  if declared_commit is None else declared_commit}
    spec = candidate_spec({**value, 'image': image_spec})
    target = output / FIRMWARE_NAME
    require(not target.is_symlink(), 'Refusing symlink MCU image')
    with tempfile.NamedTemporaryFile(dir=output, prefix='.mcu-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(image)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    value['image'] = image_spec
    if symbols is not None:
        target = output / 'mcu.elf'
        require(not target.is_symlink(), 'Refusing symlink MCU symbols')
        target.write_bytes(symbols)
    return spec
