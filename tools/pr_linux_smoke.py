"""Prepare an exact Linux bundle and summarize its PR smoke tests."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
from urllib.request import HTTPRedirectHandler, build_opener

from fone_testing.domains.firmware.candidates import download_archive, write_json
from fone_testing.infrastructure.lab.client import prepare_command
from fone_testing.reporting.evidence.redaction import scrub_json


BUNDLE_URL = re.compile(
    r'https://(?:dl-linux-images|(?:cdn-)?update\.flipper\.net)\.flipp\.dev/[A-Za-z0-9_./-]+\.tar\.zst'
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(args):
    if not BUNDLE_URL.fullmatch(args.bundle_url):
        raise SystemExit('Expected a direct .tar.zst URL on a Flipper artifact host')

    archive = {'url': args.bundle_url, 'size_bytes': args.bundle_size, 'sha256': args.bundle_sha256}
    candidate = {
        'schema': 1,
        'hardware': 'flipper-one',
        'linux': {
            'format': 'bundle-tar-zst',
            'sha256': args.bundle_sha256,
            'data_policy': 'reset',
            'expect': {'BUILD_ID': args.build_id, 'kernel': args.kernel_release, 'profile': 'Desktop'},
        },
    }
    args.output.mkdir(parents=True, exist_ok=True)
    args.results.mkdir(parents=True, exist_ok=True)
    write_json(args.results / 'provenance.json', {'archive': archive})
    write_json(args.results / 'candidate.json', candidate)

    opener = build_opener(NoRedirect())
    opener.addheaders = [('User-Agent', 'flipperone-system-tests/1'), ('Accept', '*/*')]
    download_archive(archive, args.output, open_url=lambda url: opener.open(url, timeout=60))


def prepare(args):
    result = subprocess.run(prepare_command(args.results / 'candidate.json'), stdout=subprocess.PIPE, check=False)
    if result.stdout:
        response = json.loads(result.stdout)
        response.pop('lease', None)
        write_json(args.results / 'prepared.json', scrub_json(response))
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def summary(args):
    # Count native test results once, including setup/teardown errors. Pytest
    # phase counters can count both a passed call and a failed teardown.
    statuses = ('passed', 'failed', 'broken', 'skipped', 'unknown')
    counts = Counter()
    for path in (args.results / 'allure-results').glob('*-result.json'):
        status = json.loads(path.read_text()).get('status', 'unknown')
        counts[status if status in statuses else 'unknown'] += 1
    text = (f'## PR Linux smoke tests\n\nTest step: **{args.test_outcome}**\n\n'
            '| Total | Passed | Failed | Broken (errors) | Skipped | Unknown |\n'
            '| ---: | ---: | ---: | ---: | ---: | ---: |\n'
            f'| {sum(counts.values())} | ' + ' | '.join(str(counts[s]) for s in statuses) + ' |\n\n')
    if not counts:
        text += 'No test results were collected; inspect the preparation and test steps.\n\n'
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('a') as stream:
        stream.write(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results', type=Path, default=Path('test-results'))
    commands = parser.add_subparsers(required=True)

    fetch = commands.add_parser('download', help='Download and verify the published bundle')
    fetch.add_argument('--output', type=Path, required=True)
    fetch.add_argument('--bundle-url', required=True)
    fetch.add_argument('--bundle-size', type=int, required=True)
    fetch.add_argument('--bundle-sha256', required=True)
    fetch.add_argument('--build-id', required=True)
    fetch.add_argument('--kernel-release', required=True)
    fetch.set_defaults(command=download)

    install = commands.add_parser('prepare', help='Install the uploaded bundle and save the report')
    install.set_defaults(command=prepare)

    report = commands.add_parser('summary', help='Append native test counts to the GitHub job summary')
    report.add_argument('--output', type=Path, required=True)
    report.add_argument('--test-outcome', choices=('success', 'failure', 'cancelled', 'skipped'), required=True)
    report.set_defaults(command=summary)

    args = parser.parse_args()
    return args.command(args)


if __name__ == '__main__':
    raise SystemExit(main())
