"""Build the isolated recovery inputs from the candidate already installed by Nightly."""
import argparse
import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fone_testing.infrastructure.builds import candidates
from fone_testing.infrastructure.lab.contracts import network_from_lease
from fone_testing.infrastructure.lab.lease import read_lease
from fone_testing.runtime.artifacts import read_json, write_json
from fone_testing.runtime.errors import Failure
from fone_testing.sdk import DeviceResources, Linux
from tests.e2e.mcu_recovery.session import INPUT_LIMITS, verified_linux
from tests.preparation.receipts import verified_preparation

PERIPHERY = ('https://files.pythonhosted.org/packages/0a/b8/'
             '423ab1d47cb61efc54461107177abb69a1390ac84885eff3ba83a00fd8f4/'
             'python_periphery-2.4.1-py2.py3-none-any.whl')
PERIPHERY_SHA256 = '8ab14002e7520966fae7a3b9c56d98ddaf4c1b78c5f5b2c7153cedc3846fd56a'


def download_inputs(provenance, output):
    mcu = provenance['mcu']
    url = mcu['manifest_url']
    client = candidates.Client()
    publication = client.json(url)
    if client.evidence[url] != provenance['metadata_sha256'][url]:
        raise Failure('MCU publication changed since candidate selection')
    files = candidates.file_map(publication['files'])

    def fetch(name, source, digest=None, size=None):
        with candidates.request(source) as response:
            data = response.read(INPUT_LIMITS[name] + 1)
        if not 0 < len(data) <= INPUT_LIMITS[name] or (size is not None and len(data) != size):
            raise Failure('Invalid recovery input size: ' + name)
        actual = hashlib.sha256(data).hexdigest()
        if digest is not None and actual != digest:
            raise Failure('Recovery input checksum mismatch: ' + name)
        path = output / source.rsplit('/', 1)[1]
        path.write_bytes(data)
        return {'path': path.name, 'sha256': actual}

    artifacts = {}
    for name, path in (('recovery', 'f2/flipperone-mcu-recovery.uf2'), ('normal', 'f2/flipperone-mcu-firmware.bin')):
        item = files[path]
        artifacts[name] = fetch(name, url.removesuffix('manifest.json') + path, item['sha256'], item['size'])
    # Buildbot publishes the images, not the updater. Use the same immutable MCU source revision.
    source = 'https://raw.githubusercontent.com/flipperdevices/flipperone-mcu-firmware/'
    artifacts['updater'] = fetch('updater', source + mcu['revision'] + '/scripts/updater.py')
    artifacts['periphery'] = fetch('periphery', PERIPHERY, PERIPHERY_SHA256)
    return artifacts


def prepare(candidate_dir, results, output):
    candidate, provenance = candidates.load_selection(candidate_dir)
    lease = read_lease()
    # Ordinary product failures do not invalidate the installation. Interrupted
    # sessions and failed crash recovery cannot hand the DUT to a flash test.
    for stage in ('system', 'units'):
        summary = read_json(results / stage / 'summary.json')
        if summary['profile'] != 'qualification-mcu-' + stage or summary.get('handover_ready') is not True:
            raise Failure('Unsafe MCU recovery handover from ' + stage)
    _, prepared, _ = verified_preparation(candidate, results / 'units', lease)
    version = prepared['report']['versions']['mcu']['rp2350_firmware_version']
    network = network_from_lease(lease)
    output.mkdir(mode=0o700)
    artifacts = download_inputs(provenance, output)
    resources = DeviceResources(output=output, timeout_seconds=120)
    resources.network = network
    expected = candidate['linux']['expect']
    linux = verified_linux(Linux(resources), expected)
    write_json(output / 'inputs.json', {
        'schema': 1, 'hardware': 'flipper-one', 'target': 'f2',
        'source_revision': provenance['mcu']['revision'],
        'expect': {**candidate['mcu']['expect'], 'rp2350_firmware_version': version},
        'linux': {**expected, 'root_uuid': linux['root_uuid']}, **artifacts,
    })


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate-dir', type=Path, required=True)
    parser.add_argument('--results', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    prepare(args.candidate_dir, args.results, args.output)
