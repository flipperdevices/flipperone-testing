"""Download and prepare an exact Linux bundle for PR smoke tests."""
import argparse
import json
from pathlib import Path
import re
import subprocess
from urllib.request import HTTPRedirectHandler, build_opener

from fone_testing.domains.firmware.candidates import download_archive, write_json
from fone_testing.reporting.evidence.redaction import scrub_json


BUNDLE_URL = re.compile(
    r'https://(?:dl-linux-images|update\.flipper\.net)\.flipp\.dev/[A-Za-z0-9_./-]+\.tar\.zst'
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
    download_archive(archive, args.output, open_url=lambda url: opener.open(url, timeout=60))


def prepare(args):
    result = subprocess.run(
        ['fo', 'prepare', 'dut0', '--manifest', str(args.results / 'candidate.json'), '--state', 'linux'],
        stdout=subprocess.PIPE, check=False,
    )
    if result.stdout:
        response = json.loads(result.stdout)
        response.pop('lease', None)
        write_json(args.results / 'prepared.json', scrub_json(response))
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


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

    args = parser.parse_args()
    return args.command(args)


if __name__ == '__main__':
    raise SystemExit(main())
