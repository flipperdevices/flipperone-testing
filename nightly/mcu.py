"""Pinned MCU firmware preparation and strict, finite MCU CLI checks."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import math
from pathlib import Path
import re
import tempfile

from nightly import lab_tools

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


def resolve_metadata(client, bundle_manifest, sources):
    from nightly.resolve import ARTIFACTS, file_map, one, source_map, successful_build
    revision = sources['mcu-firmware']['revision']
    item = one((v for v in bundle_manifest['items'] if v['name'] == 'mcu-firmware'), 'MCU bundle item')
    key = f'mcu-firmware/mcu={revision}'
    require(item['builder'] == 'mcu-firmware' and item['artifact_key'] == key, 'MCU artifact identity mismatch')
    url = ARTIFACTS + key + '/manifest.json'
    manifest = client.json(url)
    stamps = source_map(manifest['sourcestamps'])
    require(stamps['mcu-firmware']['revision'] == revision, 'MCU source revision mismatch')
    require(manifest['build']['builder'] == 'mcu-firmware', 'Unexpected MCU builder')
    build = successful_build(client, 12, manifest['build']['number'])
    firmware = file_map(manifest['files'])['f2/flipperone-mcu-firmware.uf2']
    bundled = file_map(bundle_manifest['files'])['mcu/' + firmware['path']]
    require(all(firmware[k] == bundled[k] for k in ('sha256', 'size')), 'MCU bundle/checksum mismatch')
    parser = Links()
    parser.feed(client.text(INDEX))
    # Buildbot and GitHub publish independently. The table's content is pinned
    # by the qualified converter; its publishing commit need not match firmware.
    table = one((v for v in parser.links if re.fullmatch(TABLE_NAME, v)), 'published dev partition table')
    tool = converter()
    return {'revision': revision, 'branch': 'dev', 'target': '2', 'manifest_url': url,
            'converter': tool,
            'build': build, 'sourcestamps': manifest['sourcestamps'],
            'firmware': {'url': ARTIFACTS + key + '/' + firmware['path'],
                         'sha256': firmware['sha256'], 'size_bytes': firmware['size']},
            'partition_table': {'url': INDEX + table,
                                'sha256': tool['policy']['partition_table_sha256'], 'size_bytes': 512}}


def validate_metadata(value, revision):
    from nightly.resolve import ARTIFACTS, REVISION, SHA256
    require(REVISION.fullmatch(revision) and value['revision'] == revision
            and value['branch'] == 'dev' and value['target'] == '2', 'Invalid selected MCU identity')
    base = ARTIFACTS + f'mcu-firmware/mcu={revision}'
    require(value['manifest_url'] == base + '/manifest.json'
            and value['firmware']['url'] == base + '/f2/flipperone-mcu-firmware.uf2', 'Invalid MCU artifact URL')
    build = value['build']
    require(build['builderid'] == 12 and build['complete'] is True and build['results'] == 0,
            'MCU build is not successful')
    tool = converter()
    require(value.get('converter') == tool, 'MCU converter does not match the saved selection')
    firmware, table = value['firmware'], value['partition_table']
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
    return {'format': 'uf2', 'sha256': image['sha256'], 'expect': {
        'rp2350_firmware_commit': runtime_commit, 'rp2350_firmware_commit_dirty': 'false',
        'rp2350_firmware_target': '2'}}


def runtime_commit(image, revision):
    """Read the exact NUL-terminated SHA literal from verified UF2 payloads.

    Builders abbreviate git SHAs differently. The full source revision remains
    pinned; missing or ambiguous literals fail. Exclude UF2 headers and padding
    before matching, because a string may span multiple payload pages.
    """
    payload = b''.join(image[i+32:i+288] for i in range(0, len(image), 512))
    values = {v.decode('ascii') for v in re.findall(rb'\x00([0-9a-f]{7,40})(?=\x00)', payload)
              if revision.startswith(v.decode('ascii'))}
    require(len(values) == 1, 'Missing or ambiguous embedded MCU commit')
    return values.pop()


def download_image(value, output, *, open_url):
    """Bounded download, exact hashes, qualified A/B layout; no hardware access."""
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
                  'runtime_commit': runtime_commit(image, value['revision']),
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
    return spec


def clean(text):
    return ANSI.sub('', text).replace('\r', '')


def properties(text):
    pairs = re.findall(r'^([A-Za-z0-9_.]+)\s*:\s*(.*?)\s*$', clean(text), re.M)
    require(len(pairs) == len(dict(pairs)), 'Duplicate MCU property')
    return dict(pairs)


def identity(text, expected, uid):
    value = properties(text)
    require(all(value.get(k) == v for k, v in expected.items()), 'MCU candidate identity mismatch')
    require(bool(re.fullmatch(r'[0-9a-f]{16}', uid)) and value.get('rp2350_hardware_uid') == uid,
            'MCU hardware UID changed')
    return value


def heap(text):
    names = ('Free heap size', 'Total heap size', 'Minimum heap size', 'Maximum heap block')
    # Heap's human-readable keys contain spaces, unlike property-style CLI output.
    pairs = re.findall(r'^(Free heap size|Total heap size|Minimum heap size|Maximum heap block): (\d+)$', clean(text), re.M)
    require(len(pairs) == 4 and len(dict(pairs)) == 4, 'Incomplete MCU heap response')
    value = {k: int(v) for k, v in pairs}
    free, total, minimum, block = (value[k] for k in names)
    require(0 < minimum <= free <= total and 0 < block <= free, 'Invalid MCU heap accounting')
    return value


def uptime(text):
    values = re.findall(r'(?:^|\n)Uptime: (\d+)h(\d+)m(\d+)s(?=\s|control>:|$)', clean(text))
    require(len(values) == 1, 'Incomplete MCU uptime response')
    h, m, s = map(int, values[0])
    require(m < 60 and s < 60, 'Invalid MCU uptime')
    return h * 3600 + m * 60 + s


def continuous_uptime(before, after, elapsed):
    require(0 <= after - before and abs((after - before) - elapsed) <= 5,
            'MCU uptime discontinuity: possible unexpected reset')


def power(text):
    value = properties(text)
    require(value.get('state') in ('charged', 'charging', 'discharging'), 'Invalid MCU power state')
    for name, unit in {'BAT.level': '%', 'BAT.voltage': 'mV', 'BAT.NTC': 'C',
                       'USB.voltage': 'mV', 'charger.temperature': 'C'}.items():
        require(name in value, 'Missing MCU power reading: ' + name)
        number = re.fullmatch(r'(-?\d+(?:\.\d+)?)\s*(%|mV|C)', value[name])
        require(number is not None and number[2] == unit and math.isfinite(float(number[1])),
                'Invalid MCU power reading: ' + name)
    require(0 <= float(value['BAT.level'].rstrip('%')) <= 100, 'Invalid battery percentage')
    require(value.get('charger.enabled') in ('0', '1'), 'Invalid MCU charger enable flag')
    require(float(value['BAT.voltage'].split()[0]) > 0, 'MCU reports no battery voltage')
    return value


def desktop(text):
    values = re.findall(r'^running app: ([a-z0-9_]+)$', clean(text), re.M)
    # RAM installation starts cpu_app_maskrom; its app ID survives CPU reboot.
    # Both app variants are accepted by fo-lab's ordinary Linux-ready contract.
    require(len(values) == 1 and values[0] in ('cpu_app_start', 'cpu_app_maskrom'),
            'MCU desktop is not running a CPU app')
    return {'running_app': values[0]}


def standalone_desktop(text):
    text = clean(text)
    require(len(re.findall(r'^no app is running\s*$', text, re.M)) == 1
            and not re.search(r'^running app:', text, re.M), 'MCU desktop still runs an app in standalone mode')
    return {'running_app': None}


def smoke_desktop(text):
    # The state-only MCU mode leaves CPU power unchanged.
    if re.search(r'^no app is running\s*$', clean(text), re.M):
        return standalone_desktop(text)
    return desktop(text)


def unit_tests(text):
    text = clean(text)
    statuses = re.findall(r'^Status: (PASSED|FAILED)\s*$', text, re.M)
    require(statuses == ['PASSED'], 'MCU unit_tests did not explicitly pass')
    require(not re.search(r'\b(?:FAILED\b|Leaked:|failed:|expected but was)', text),
            'MCU unit_tests reported a failure')
    cases = re.findall(r'^[.]*([a-z_][a-z0-9_]*)\([^\n]*\)\s*$', text, re.M)
    require(len(cases) == len(set(cases)), 'Repeated MCU unit-test case')
    for prefix in ('test_test_', 'cb_', 'nvm_', 'clay_'):
        require(any(v.startswith(prefix) for v in cases), 'Incomplete MCU unit-test group: ' + prefix)
    consumed = re.findall(r'Consumed: (\d+) ms', text)
    require(len(consumed) == 1, 'MCU unit_tests completion timing missing')
    return {'status': 'passed', 'executed_cases': cases, 'duration_ms': int(consumed[0])}
