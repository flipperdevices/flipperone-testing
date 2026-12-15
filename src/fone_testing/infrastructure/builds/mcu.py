"""Pinned MCU firmware preparation and strict, finite MCU CLI checks."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError

import fone_testing.infrastructure.lab.tools as lab_tools

INDEX = 'https://update.flipperzero.one/builds/flipper-one-mcu/dev/'
TABLE_NAME = r'flipper-one-mcu-partition-table-dev-\d{8}-[0-9a-f]{8}\.uf2'
MAX_UF2_BYTES = 32 * 1024**2
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def converter():
    """The installed tool owns the qualified layout and partition-table pin."""
    digest = lab_tools.tool_sha256()
    policy = lab_tools.mcu_image('--describe')
    require(policy.get('schema') == 1
            and isinstance(policy.get('layout'), str)
            and re.fullmatch(r'[a-z0-9-]+', policy['layout'])
            and isinstance(policy.get('partition_table_sha256'), str)
            and re.fullmatch(r'[0-9a-f]{64}', policy['partition_table_sha256'])
            and isinstance(policy.get('flash_end'), str)
            and re.fullmatch(r'0x[0-9a-f]+', policy['flash_end']), 'Invalid MCU converter policy')
    require(lab_tools.tool_sha256() == digest, 'MCU converter changed while reading policy')
    return {'sha256': digest, 'policy': policy}


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.links.extend(value for name, value in attrs if name == 'href')


def artifact_keys(revision, ref):
    """New publications include their exact ref. Only dev also had unqualified keys."""
    key = f'mcu-firmware/mcu={revision}'
    qualified = f'{key}__ref={ref}'
    return (qualified, key) if ref == 'dev' else (qualified,)


def resolve_revision(client, revision, *, bundled=None, ref='dev', key=None):
    """Resolve the bundle's exact publication or a standalone dev revision."""
    from fone_testing.infrastructure.builds.candidates import (
        ARTIFACTS, REVISION, file_map, mcu_publication_ref, one, source_map, successful_build,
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
    firmware = files['f2/flipperone-mcu-firmware.uf2']
    elf = files['f2/flipperone-mcu-firmware.elf']
    if bundled is not None:
        require(all(firmware[k] == bundled[k] for k in ('sha256', 'size')), 'MCU bundle/checksum mismatch')
    parser = Links()
    parser.feed(client.text(INDEX))
    # Buildbot and GitHub publish independently. The table's content is pinned
    # by the qualified converter; its publishing commit need not match firmware.
    table = one((v for v in parser.links if re.fullmatch(TABLE_NAME, v)), 'published dev partition table')
    tool = converter()
    return {'revision': revision, 'branch': ref, 'target': '2', 'manifest_url': url,
            'converter': tool,
            'build': build, 'sourcestamps': manifest['sourcestamps'],
            'symbols': {'url': ARTIFACTS + key + '/' + elf['path'],
                        'sha256': elf['sha256'], 'size_bytes': elf['size']},
            'firmware': {'url': ARTIFACTS + key + '/' + firmware['path'],
                         'sha256': firmware['sha256'], 'size_bytes': firmware['size']},
            'partition_table': {'url': INDEX + table,
                                'sha256': tool['policy']['partition_table_sha256'], 'size_bytes': 512}}



def resolve_metadata(client, bundle_manifest, sources, ref):
    from fone_testing.infrastructure.builds.candidates import file_map, one
    revision = sources['mcu-firmware']['revision']
    item = one((v for v in bundle_manifest['items'] if v['name'] == 'mcu-firmware'), 'MCU bundle item')
    require(item['builder'] == 'mcu-firmware' and isinstance(item['artifact_key'], str),
            'Unexpected MCU artifact builder or key')
    bundled = file_map(bundle_manifest['files'])['mcu/f2/flipperone-mcu-firmware.uf2']
    return resolve_revision(client, revision, bundled=bundled, ref=ref, key=item['artifact_key'])


def validate_metadata(value, revision, ref='dev'):
    from fone_testing.infrastructure.builds.candidates import ARTIFACTS, REVISION, SHA256
    require(REVISION.fullmatch(revision) and value['revision'] == revision
            and value['branch'] == ref and value['target'] == '2', 'Invalid selected MCU identity')
    bases = [ARTIFACTS + key for key in artifact_keys(revision, ref)]
    base = next((base for base in bases if value['manifest_url'] == base + '/manifest.json'), None)
    require(base and value['firmware']['url'] == base + '/f2/flipperone-mcu-firmware.uf2',
            'Invalid MCU artifact URL')
    build = value['build']
    require(build['builderid'] == 12 and build['complete'] is True and build['results'] == 0,
            'MCU build is not successful')
    tool = converter()
    require(value.get('converter') == tool, 'MCU converter does not match the saved selection')
    firmware, table = value['firmware'], value['partition_table']
    if 'symbols' in value:
        elf = value['symbols']
        require(elf['url'] == base + '/f2/flipperone-mcu-firmware.elf'
                and type(elf['size_bytes']) is int and 0 < elf['size_bytes'] <= 64 * 1024**2
                and SHA256.fullmatch(elf['sha256']), 'Invalid MCU symbols constraints')
    require(type(firmware['size_bytes']) is int and 0 < firmware['size_bytes'] <= MAX_UF2_BYTES
            and SHA256.fullmatch(firmware['sha256']), 'Invalid MCU firmware constraints')
    require(re.fullmatch(re.escape(INDEX) + TABLE_NAME, table['url'])
            and table['sha256'] == tool['policy']['partition_table_sha256'] and table['size_bytes'] == 512,
            'Unqualified MCU partition table')


def candidate_spec(value):
    image = value['image']
    require(re.fullmatch(r'[0-9a-f]{64}', image['sha256'])
            and type(image['size_bytes']) is int and 0 < image['size_bytes'] <= MAX_UF2_BYTES,
            'Invalid addressed MCU image')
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


def download_image(value, output, *, open_url, declared_commit=None):
    """Bounded download, exact hashes, qualified A/B layout; no hardware access.

    An artifact states the commit it was built from, so a caller that read that
    identity passes it as `declared_commit`. A published image states nothing, so
    the commit is read back out of the converted image instead.
    """
    output = Path(output)
    def fetch(spec):
        with open_url(spec['url']) as response:
            data = response.read(spec['size_bytes'] + 1)
        require(len(data) == spec['size_bytes'] and hashlib.sha256(data).hexdigest() == spec['sha256'],
                'MCU artifact size/SHA-256 mismatch')
        return data
    tool = converter()
    require(value.get('converter') == tool, 'MCU converter does not match the saved selection')
    firmware, table = fetch(value['firmware']), fetch(value['partition_table'])
    symbols = fetch(value['symbols']) if 'symbols' in value else None
    require(symbols is None or symbols[:4] == b'\x7fELF', 'MCU symbols artifact is not ELF')
    require(value['partition_table']['sha256'] == tool['policy']['partition_table_sha256'],
            'Unqualified MCU partition table')
    with tempfile.TemporaryDirectory(dir=output, prefix='.mcu-convert-') as directory:
        root = Path(directory)
        (root / 'firmware.uf2').write_bytes(firmware)
        (root / 'table.uf2').write_bytes(table)
        converted = root / 'image.uf2'
        receipt = lab_tools.mcu_image('--firmware', root / 'firmware.uf2',
                                      '--partition-table', root / 'table.uf2', '--output', converted)
        require(lab_tools.tool_sha256() == tool['sha256'], 'MCU converter changed during conversion')
        require(converted.is_file() and not converted.is_symlink()
                and 0 < converted.stat().st_size <= MAX_UF2_BYTES, 'Missing or oversized converted MCU image')
        image = converted.read_bytes()
        expected = {**tool['policy'], 'firmware_sha256': value['firmware']['sha256'],
                    'sha256': hashlib.sha256(image).hexdigest(), 'bytes': len(image)}
        require(all(receipt.get(k) == v for k, v in expected.items()), 'MCU converter receipt mismatch')
    image_spec = {'sha256': expected['sha256'], 'size_bytes': len(image),
                  'filename': 'mcu-swd.uf2', 'verified_local': True,
                  'runtime_commit': runtime_commit(image, value['revision'])
                  if declared_commit is None else declared_commit,
                  'layout': tool['policy']['layout'], 'data_start': tool['policy']['flash_end'],
                  'converter_sha256': tool['sha256']}
    spec = candidate_spec({**value, 'image': image_spec})
    target = output / 'mcu-swd.uf2'
    require(not target.is_symlink(), 'Refusing symlink MCU image')
    with tempfile.NamedTemporaryFile(dir=output, prefix='.mcu-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(image)
            stream.flush()
            import os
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
