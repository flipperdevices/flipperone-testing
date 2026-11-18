"""Prepare the current workflow's f2 artifact and one pinned Linux candidate."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re

from fone_testing.domains.firmware import candidates, mcu

SOURCE = 'flipperdevices/flipperone-mcu-firmware'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def source_identity(commit, suffix, environment):
    """The reusable workflow retains its caller's PR event and run identity."""
    require(environment['GITHUB_REPOSITORY'] == SOURCE
            and environment['GITHUB_EVENT_NAME'] == 'pull_request', 'Expected the MCU PR workflow')
    event = json.loads(Path(environment['GITHUB_EVENT_PATH']).read_text())
    pr = event['pull_request']
    require(pr['head']['repo']['full_name'] == SOURCE and not pr['head']['repo']['fork']
            and pr['head']['sha'] == commit and re.fullmatch(r'[0-9a-f]{40}', commit),
            'Expected the exact internal PR head commit')
    require(isinstance(suffix, str) and 0 < len(suffix) <= 200
            and not any(c in suffix for c in '/\\')
            and not any(ord(c) < 32 or ord(c) == 127 for c in suffix), 'Invalid artifact suffix')
    for key in ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT'):
        require(re.fullmatch(r'[1-9][0-9]*', environment[key]), 'Invalid ' + key)
    return {'source_repository': SOURCE, 'run_id': int(environment['GITHUB_RUN_ID']),
            'run_attempt': int(environment['GITHUB_RUN_ATTEMPT']), 'pr_number': pr['number'],
            'firmware_commit': commit, 'source_sha': environment['GITHUB_SHA'],
            'artifact_name': 'firmware-f2',
            'uf2_name': f'flipper-one-mcu-f2-firmware-{suffix}.uf2',
            'table_name': f'flipper-one-mcu-partition-table-{suffix}.uf2',
            'source_run_url': f"https://github.com/{SOURCE}/actions/runs/{environment['GITHUB_RUN_ID']}"}


def read_images(directory, value):
    images = {}
    for field, hash_field in (('uf2_name', 'uf2_sha256'), ('table_name', 'table_sha256')):
        path = directory / value[field]
        require(not path.is_symlink() and path.is_file()
                and 0 < path.stat().st_size <= mcu.MAX_UF2_BYTES, 'Missing or oversized ' + value[field])
        data = path.read_bytes()
        images[value[field]] = data
        value[hash_field] = hashlib.sha256(data).hexdigest()
    return images


def prepare(value, artifact_dir, output, *, build_number=None, channel='nightly'):
    # Only download-artifact's same-run path supplies these files. No external
    # repository/run-id/token inputs are accepted by the workflow.
    images = read_images(artifact_dir, value)
    tool = mcu.converter()
    require(value['table_sha256'] == tool['policy']['partition_table_sha256'], 'Unqualified MCU partition table')
    require(channel in candidates.CHANNELS, 'Invalid Linux channel')
    require((type(build_number) is int and build_number > 0)
            or (build_number is None and channel == 'nightly'), 'An explicit Linux build is required outside nightly')
    candidate, provenance = candidates.resolve(candidates.Client(), build_number, channel=channel)
    output.mkdir(parents=True, exist_ok=True)
    provenance['mcu_pr'] = value
    candidates.write_json(output / 'provenance.json', provenance)
    candidates.download_archive(provenance['archive'], output)
    provenance['archive']['verified_local'] = True
    selected = {'revision': value['firmware_commit'], 'converter': tool,
        'firmware': {'url': value['uf2_name'], 'sha256': value['uf2_sha256'],
                     'size_bytes': len(images[value['uf2_name']])},
        'partition_table': {'url': value['table_name'], 'sha256': value['table_sha256'],
                            'size_bytes': len(images[value['table_name']])}}
    candidate['mcu'] = mcu.download_image(selected, output, open_url=lambda name: io.BytesIO(images[name]))
    provenance['mcu'] = selected
    candidates.write_json(output / 'candidate.json', candidate)
    candidates.write_json(output / 'provenance.json', provenance)
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as stream:
        stream.write(f"MCU PR #{value['pr_number']} · `{value['firmware_commit']}`\n\n"
                     f"[Source build]({value['source_run_url']}) · artifact `{value['artifact_name']}`\n\n"
                     f"UF2 SHA-256: `{value['uf2_sha256']}`\n\n"
                     f"Pinned Linux: `{candidate['linux']['expect']}`\n\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--artifact-dir', type=Path, required=True)
    args = parser.parse_args()
    value = source_identity(os.environ['MCU_COMMIT'], os.environ['MCU_ARTIFACT_SUFFIX'], os.environ)
    build = os.getenv('BUILD_NUMBER', '')
    prepare(value, args.artifact_dir, args.output, build_number=int(build) if build else None,
            channel=os.getenv('BUNDLE_CHANNEL', 'nightly'))


if __name__ == '__main__':
    main()
