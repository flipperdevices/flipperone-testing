"""Install one verified Nightly bundle before a F1 02 Hermes investigation."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from fone_testing.domains.firmware import candidates
from fone_testing.domains.firmware.contracts import check_mcu_prepare, check_prepare
from fone_testing.infrastructure.lab.client import prepare_command, upload_command
from fone_testing.reporting.evidence.redaction import scrub_json, sensitive_values
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure
from hermes_ci import RunError, load_lease


def select(build_number, directory):
    argv = ['--channel', 'nightly', '--with-mcu', '--download', '--output', str(directory)]
    if build_number is not None:
        argv.extend(('--build-number', str(build_number)))
    if candidates.main(argv):
        raise Failure('Could not select and verify the Nightly bundle')
    return read_json(directory / 'provenance.json')


def prepare(build_number, output, summary):
    lease = load_lease()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='hermes-bundle-') as scratch:
        directory = Path(scratch)
        provenance = select(build_number, directory)
        manifest = directory / 'candidate.json'
        candidate = read_json(manifest)
        if set(candidate) != {'schema', 'hardware', 'linux', 'mcu'}:
            raise Failure('Expected one complete Linux and MCU bundle for F1 02')

        candidates.write_json(output / 'candidate.json', candidate)
        candidates.write_json(output / 'provenance.json', provenance)
        subprocess.run(upload_command(directory / 'mcu-swd.uf2'), check=True, timeout=90)
        subprocess.run(upload_command(directory / 'bundle.tar.zst'), check=True, timeout=300)
        result = subprocess.run(prepare_command(manifest), stdout=subprocess.PIPE, timeout=3700)

    response = json.loads(result.stdout)
    response.pop('lease', None)
    candidates.write_json(output / 'prepared.json', scrub_json(response, sensitive_values(lease)))
    if result.returncode:
        raise Failure('fo-lab could not install the bundle. See firmware/prepared.json.')
    check_prepare(candidate, response)
    check_mcu_prepare(candidate, response)
    versions = response['report']['versions']
    linux = versions['linux']
    installed = versions['mcu']['rp2350_firmware_commit']
    with summary.open('a', encoding='utf-8') as stream:
        stream.write(
            f"### Verified Nightly bundle installation\n\n"
            f"- Bundle: `{provenance['bundle']['version']}` (build `{provenance['build']['number']}`)\n"
            f"- Installed Linux: build `{linux['BUILD_ID']}`, kernel `{linux['kernel']}`, "
            f"profile `{linux['profile']}`\n"
            f"- Selected MCU revision: `{provenance['mcu']['revision']}`\n"
            f"- Installed MCU commit: `{installed}`\n"
            f"- Lease: `{lease['lease']}`\n\n"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-number', type=int, help='Nightly bundle build number. Omit for the latest.')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--github-summary', type=Path, required=True)
    args = parser.parse_args()
    try:
        prepare(args.build_number, args.output, args.github_summary)
    except (Failure, RunError, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        print(f'Nightly bundle preparation failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
