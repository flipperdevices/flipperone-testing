"""Install a verified MCU-only candidate before a F1 02 Hermes investigation."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from fone_testing.domains.firmware import candidates, mcu
from fone_testing.domains.firmware.contracts import check_mcu_prepare
from fone_testing.infrastructure.lab.client import prepare_command, upload_command
from fone_testing.reporting.evidence.redaction import scrub_json, sensitive_values
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure
from hermes_ci import RunError, load_lease


def select(revision, directory):
    if not revision:
        if candidates.main(['--channel', 'nightly', '--mcu-only', '--download', '--output', str(directory)]):
            raise Failure('Could not select and verify the Nightly MCU')
        return read_json(directory / 'provenance.json')

    client = candidates.Client()
    selected = mcu.resolve_revision(client, revision)
    mcu.validate_metadata(selected, revision)
    spec = mcu.download_image(selected, directory, open_url=candidates.request)
    candidates.write_json(directory / 'candidate.json', {'schema': 1, 'hardware': 'flipper-one', 'mcu': spec})
    provenance = {
        'schema': 1,
        'mcu_selection': 'explicit-published-revision',
        'mcu': selected,
        'metadata_sha256': dict(client.evidence),
    }
    candidates.write_json(directory / 'provenance.json', provenance)
    return provenance


def prepare(revision, output, summary):
    lease = load_lease()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='hermes-mcu-') as scratch:
        directory = Path(scratch)
        provenance = select(revision, directory)
        manifest = directory / 'candidate.json'
        candidate = read_json(manifest)
        if set(candidate) != {'schema', 'hardware', 'mcu'}:
            raise Failure('Expected an MCU-only manifest for F1 02')

        candidates.write_json(output / 'candidate.json', candidate)
        candidates.write_json(output / 'provenance.json', provenance)
        image = directory / 'mcu-swd.uf2'
        if candidates.file_sha256(image) != candidate['mcu']['sha256']:
            raise Failure('The MCU file differs from the selected SHA-256')
        subprocess.run(upload_command(image), check=True, timeout=90)
        result = subprocess.run(prepare_command(manifest), stdout=subprocess.PIPE, timeout=1300)

    response = json.loads(result.stdout)
    response.pop('lease', None)
    candidates.write_json(output / 'prepared.json', scrub_json(response, sensitive_values(lease)))
    if result.returncode:
        raise Failure('fo-lab could not prepare the MCU. See firmware/prepared.json.')
    check_mcu_prepare(candidate, response)
    if response['report'].get('state') != 'linux':
        raise Failure('fo-lab did not confirm the requested Linux runtime after flashing the MCU')

    source = f"Nightly build `{provenance['build']['number']}`" if not revision else 'Explicit published revision'
    installed = response['report']['versions']['mcu']['rp2350_firmware_commit']
    with summary.open('a', encoding='utf-8') as stream:
        stream.write(
            f"### Verified MCU preparation\n\n"
            f"- Source: {source}\n"
            f"- Selected MCU revision: `{provenance['mcu']['revision']}`\n"
            f"- Installed MCU commit: `{installed}`\n"
            f"- Lease: `{lease['lease']}`\n\n"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', default='', help='Full published dev MCU SHA. Empty selects Nightly.')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--github-summary', type=Path, required=True)
    args = parser.parse_args()
    try:
        prepare(args.revision.strip(), args.output, args.github_summary)
    except (Failure, RunError, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        print(f'MCU preparation failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
