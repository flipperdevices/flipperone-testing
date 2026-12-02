"""Prepare exact published MCU PR firmware with a pinned Linux candidate, without a DUT."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from fone_testing.domains.firmware import candidates, mcu
from fone_testing.reporting.allure import publication
from fone_testing.reporting.allure.config import DEFAULT_BUCKET, DEFAULT_REGION, report_prefix

SOURCE = 'flipperdevices/flipperone-mcu-firmware'
FIRMWARE_BASE = 'https://update.flipperzero.one/builds/flipper-one-mcu/'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def api(path):
    token = os.environ['MCU_PR_TEST_TOKEN']
    require(bool(token), 'MCU_PR_TEST_TOKEN is required')
    request = Request('https://api.github.com/repos/' + SOURCE + path, headers={
        'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28'})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def validate_request(value):
    # Schema 3 sends image URLs only; the receiver pins what it downloads.
    require(isinstance(value, dict) and value.get('schema') in (2, 3), 'Invalid MCU smoke request schema')
    hashed = value['schema'] == 2
    for key in ('run_id', 'run_attempt', 'pr_number'):
        require(type(value.get(key)) is int and value[key] > 0, 'Invalid ' + key)
    hashes = (('uf2_sha256', 64), ('table_sha256', 64)) if hashed else ()
    for key, size in (('firmware_commit', 40), ('source_sha', 40), *hashes):
        require(isinstance(value.get(key), str) and re.fullmatch('[0-9a-f]{' + str(size) + '}', value[key]),
                'Invalid ' + key)
    require(value.get('request_id') == f"mcu-{value['run_id']}-{value['run_attempt']}", 'Invalid request ID')
    require(value.get('linux_channel') in candidates.CHANNELS, 'Invalid Linux channel')
    build = value.get('linux_build_number')
    require((type(build) is int and build > 0)
            or (build is None and value['linux_channel'] == 'nightly'), 'Invalid linux_build_number')
    for field in ('uf2', 'table'):
        url = value.get(field + '_url')
        require(isinstance(url, str) and url.startswith(FIRMWARE_BASE), 'Invalid ' + field + ' URL')
        parsed = urlsplit(url)
        require(not parsed.query and not parsed.fragment
                and not any(part in ('.', '..') for part in parsed.path.split('/')), 'Invalid image path')
        size = value.get(field + '_size')
        require(not hashed or (type(size) is int and 0 < size <= mcu.MAX_UF2_BYTES), 'Invalid ' + field + ' size')
    return value


def verify_source(value, get=api):
    run = get(f"/actions/runs/{value['run_id']}")
    require(run['event'] == 'pull_request' and run['path'] == '.github/workflows/build.yml'
            and run['head_sha'] in (value['source_sha'], value['firmware_commit'])
            and run['run_attempt'] == value['run_attempt'], 'Source build does not match the request')
    pr = get(f"/pulls/{value['pr_number']}")
    require(pr['state'] == 'open' and pr['head']['sha'] == value['firmware_commit']
            and pr['head']['repo']['full_name'] == SOURCE, 'PR is stale, closed or from a fork')
    jobs = get(f"/actions/runs/{value['run_id']}/attempts/{value['run_attempt']}/jobs?per_page=100")['jobs']
    require(any(job['name'] == 'publish' and job['conclusion'] == 'success' for job in jobs),
            'Source firmware publication has not succeeded')
    branch = pr['head']['ref']
    base = FIRMWARE_BASE + quote(branch, safe='/') + '/'
    suffix = re.escape(quote(branch.replace('/', '_'), safe='')) + r'-[0-9]{8}-' + value['firmware_commit'][:8] + r'\.uf2'
    for field, prefix in (('uf2', 'flipper-one-mcu-f2-firmware-'), ('table', 'flipper-one-mcu-partition-table-')):
        url = value[field + '_url']
        require(url.startswith(base) and re.fullmatch(re.escape(base + prefix) + suffix, url),
                'MCU image URL does not match the source PR and commit')


def pin_images(value, open_url):
    """Read each image once, bounded, and record the size and hash of what was read."""
    images = {}
    for field in ('uf2', 'table'):
        with open_url(value[field + '_url']) as response:
            body = response.read(mcu.MAX_UF2_BYTES + 1)
        require(0 < len(body) <= mcu.MAX_UF2_BYTES, 'Invalid ' + field + ' size')
        images[value[field + '_url']] = body
        value[field + '_sha256'], value[field + '_size'] = hashlib.sha256(body).hexdigest(), len(body)
    return images


def prepare(value, output):
    value = dict(validate_request(value))
    verify_source(value)
    open_url = lambda url: urlopen(url, timeout=60)
    if value['schema'] == 3:
        images = pin_images(value, open_url)
        open_url = lambda url: io.BytesIO(images[url])
    tool = mcu.converter()
    require(value['table_sha256'] == tool['policy']['partition_table_sha256'], 'Unqualified MCU partition table')
    output.mkdir(parents=True, exist_ok=True)
    source = {**value, 'source_repository': SOURCE,
              'source_run_url': f"https://github.com/{SOURCE}/actions/runs/{value['run_id']}"}
    if value['linux_build_number'] is None:
        # No pinned build: only the MCU is written and the tests run against
        # the Linux the stand already has, whose identity is read before the write.
        candidate, provenance = {'schema': 1, 'hardware': 'flipper-one'}, {'schema': 1, 'mcu_pr': source}
        linux = 'installed on the stand, not written'
    else:
        candidate, provenance = candidates.resolve(candidates.Client(), value['linux_build_number'],
                                                   channel=value['linux_channel'])
        provenance['mcu_pr'] = source
        candidates.write_json(output / 'provenance.json', provenance)
        candidates.download_archive(provenance['archive'], output)
        provenance['archive']['verified_local'] = True
        linux = f"pinned `{candidate['linux']['expect']}`"
    selected = {'revision': value['firmware_commit'], 'converter': tool,
        'firmware': {'url': value['uf2_url'], 'sha256': value['uf2_sha256'],
                     'size_bytes': value['uf2_size']},
        'partition_table': {'url': value['table_url'], 'sha256': value['table_sha256'],
                            'size_bytes': value['table_size']}}
    candidate['mcu'] = mcu.download_image(selected, output, open_url=open_url)
    provenance['mcu'] = selected
    candidates.write_json(output / 'candidate.json', candidate)
    candidates.write_json(output / 'provenance.json', provenance)
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as stream:
        stream.write(f"MCU PR #{value['pr_number']} · `{value['firmware_commit']}`\n\n"
                     f"[Source build]({provenance['mcu_pr']['source_run_url']})\n\n"
                     f"Linux: {linux}\n\n")


def receipt(value, output):
    validate_request(value)
    result = {'schema': value['schema'], 'request_id': value['request_id'], 'firmware_commit': value['firmware_commit'],
              'source_run_id': value['run_id'], 'source_run_attempt': value['run_attempt'],
              **{key: value[key] for key in ('uf2_sha256', 'table_sha256') if key in value},
              'run_id': os.environ['GITHUB_RUN_ID'], 'run_attempt': int(os.environ['GITHUB_RUN_ATTEMPT']),
              'test_outcome': os.environ['TEST_OUTCOME'], 'report_url': os.getenv('REPORT_URL', '')}
    result.update(system_outcome=os.environ['SYSTEM_OUTCOME'], units_outcome=os.environ['UNITS_OUTCOME'])
    candidates.write_json(output, result)
    body = output.read_bytes()
    key = publication.object_key(report_prefix('pr-mcu-smoke'),
                                 os.environ['GITHUB_RUN_ID'], os.environ['GITHUB_RUN_ATTEMPT'])
    key = key.removesuffix('index.html') + 'mcu-smoke-result.json'
    url = publication.public_url(DEFAULT_BUCKET, DEFAULT_REGION, None, key)
    publication.put_report(publication.make_client(DEFAULT_REGION), DEFAULT_BUCKET, key,
                           body, hashlib.sha256(body).hexdigest(), content_type='application/json')
    publication.verify_public(url, body, accept='application/json')
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as stream:
            stream.write(f'\n[MCU result receipt]({url})\n')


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
