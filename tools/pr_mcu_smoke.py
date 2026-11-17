"""Prepare an exact MCU PR artifact with a pinned Linux candidate, without a DUT."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import zipfile
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from fone_testing.domains.firmware import candidates, mcu

SOURCE = 'flipperdevices/flipperone-mcu-firmware'
MAX_ZIP = 64 * 1024**2


def require(ok, message):
    if not ok:
        raise ValueError(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def api(path):
    token = os.environ['FONE_MCU_ARTIFACTS_TOKEN']
    require(bool(token), 'FONE_MCU_ARTIFACTS_TOKEN is required')
    request = Request('https://api.github.com/repos/' + SOURCE + path, headers={
        'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28'})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def validate_request(value):
    require(isinstance(value, dict) and value.get('schema') == 1, 'Invalid MCU smoke request schema')
    for key in ('run_id', 'run_attempt', 'artifact_id', 'pr_number'):
        require(type(value.get(key)) is int and value[key] > 0, 'Invalid ' + key)
    for key, size in (('firmware_commit', 40), ('source_sha', 40), ('uf2_sha256', 64),
                      ('table_sha256', 64)):
        require(isinstance(value.get(key), str) and re.fullmatch('[0-9a-f]{' + str(size) + '}', value[key]),
                'Invalid ' + key)
    require(value.get('request_id') == f"mcu-{value['run_id']}-{value['run_attempt']}", 'Invalid request ID')
    require(value.get('linux_channel') in candidates.CHANNELS, 'Invalid Linux channel')
    build = value.get('linux_build_number')
    require((type(build) is int and build > 0)
            or (build is None and value['linux_channel'] == 'nightly'), 'Invalid linux_build_number')
    for key in ('uf2_name', 'table_name'):
        name = value.get(key)
        require(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.-]+\.uf2', name), 'Invalid ' + key)
    require(value['uf2_name'].startswith('flipper-one-mcu-f2-firmware-'), 'Only f2 firmware is supported')
    require(value['table_name'].startswith('flipper-one-mcu-partition-table-'), 'Invalid partition table name')
    return value


def verify_source(value, get=api):
    run = get(f"/actions/runs/{value['run_id']}")
    require(run['event'] == 'pull_request' and run['path'] == '.github/workflows/build.yml'
            and run['head_sha'] in (value['source_sha'], value['firmware_commit'])
            and run['run_attempt'] == value['run_attempt'], 'Source build does not match the request')
    pr = get(f"/pulls/{value['pr_number']}")
    require(pr['state'] == 'open' and pr['head']['sha'] == value['firmware_commit']
            and pr['head']['repo']['full_name'] == SOURCE, 'PR is stale, closed or from a fork')
    artifact = get(f"/actions/artifacts/{value['artifact_id']}")
    require(artifact['name'] == 'firmware-f2' and artifact['expired'] is False
            and artifact['workflow_run']['id'] == value['run_id']
            and 0 < artifact['size_in_bytes'] <= MAX_ZIP, 'Artifact does not belong to the requested f2 build')
    return artifact


def artifact_zip(artifact_id):
    # GitHub redirects to a signed storage URL. Never forward the API token to it.
    from urllib.error import HTTPError
    request = Request(f'https://api.github.com/repos/{SOURCE}/actions/artifacts/{artifact_id}/zip',
                      headers={'Authorization': 'Bearer ' + os.environ['FONE_MCU_ARTIFACTS_TOKEN']})
    try:
        build_opener(NoRedirect()).open(request, timeout=30)
    except HTTPError as error:
        require(error.code == 302, 'GitHub did not return an artifact download redirect')
        location = error.headers['Location']
    else:
        raise ValueError('Expected a signed artifact download redirect')
    require(location.startswith('https://'), 'Artifact download must use HTTPS')
    with urlopen(location, timeout=60) as response:
        content = response.read(MAX_ZIP + 1)
    require(len(content) <= MAX_ZIP, 'MCU artifact ZIP exceeds the limit')
    return content


def read_images(content, value):
    result = {}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for name, field in ((value['uf2_name'], 'uf2_sha256'), (value['table_name'], 'table_sha256')):
            matches = [item for item in archive.infolist() if item.filename == name]
            require(len(matches) == 1 and 0 < matches[0].file_size <= mcu.MAX_UF2_BYTES,
                    'Missing, repeated or oversized ' + name)
            # Read only the two selected members; no paths from the ZIP are extracted.
            with archive.open(matches[0]) as stream:
                data = stream.read(mcu.MAX_UF2_BYTES + 1)
            require(hashlib.sha256(data).hexdigest() == value[field], 'Artifact SHA-256 mismatch: ' + name)
            result[name] = data
    return result


def prepare(value, output):
    value = validate_request(value)
    artifact = verify_source(value)
    content = artifact_zip(value['artifact_id'])
    digest = artifact.get('digest')
    if digest:
        require(digest == 'sha256:' + hashlib.sha256(content).hexdigest(), 'Artifact ZIP digest mismatch')
    images = read_images(content, value)
    tool = mcu.converter()
    require(value['table_sha256'] == tool['policy']['partition_table_sha256'], 'Unqualified MCU partition table')
    # Resolve latest nightly only once; the selected build and hashes stay fixed
    # for all subsequent downloads, preparation and checks in this run.
    candidate, provenance = candidates.resolve(candidates.Client(), value['linux_build_number'],
                                               channel=value['linux_channel'])
    output.mkdir(parents=True, exist_ok=True)
    provenance['mcu_pr'] = {**value, 'source_repository': SOURCE,
        'source_run_url': f"https://github.com/{SOURCE}/actions/runs/{value['run_id']}"}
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
                     f"[Source build]({provenance['mcu_pr']['source_run_url']})\n\n"
                     f"Pinned Linux: `{candidate['linux']['expect']}`\n\n")


def receipt(value, output):
    validate_request(value)
    result = {'schema': 1, 'request_id': value['request_id'], 'firmware_commit': value['firmware_commit'],
              'source_run_id': value['run_id'], 'source_run_attempt': value['run_attempt'],
              'uf2_sha256': value['uf2_sha256'], 'run_id': os.environ['GITHUB_RUN_ID'],
              'test_outcome': os.environ['TEST_OUTCOME'], 'report_url': os.getenv('REPORT_URL', '')}
    result.update(system_outcome=os.environ['SYSTEM_OUTCOME'], units_outcome=os.environ['UNITS_OUTCOME'])
    candidates.write_json(output, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('prepare', 'receipt'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    value = json.loads(os.environ['MCU_REQUEST'])
    if args.command == 'prepare':
        prepare(value, args.output)
    else:
        receipt(value, args.output)


if __name__ == '__main__':
    main()
