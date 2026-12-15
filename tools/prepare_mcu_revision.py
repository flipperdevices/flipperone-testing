"""Pair an explicit successful published MCU revision with one pinned Linux bundle."""
import argparse
import os
from pathlib import Path

from fone_testing.infrastructure.builds import candidates, mcu


def prepare(revision, output, *, build_number=None, channel='nightly'):
    client = candidates.Client()
    candidate, provenance = candidates.resolve(client, build_number, channel=channel)
    selected = mcu.resolve_revision(client, revision)
    mcu.validate_metadata(selected, revision)
    output.mkdir(parents=True, exist_ok=True)
    provenance['mcu'] = selected
    provenance['mcu_selection'] = 'explicit-published-revision'
    candidates.write_json(output / 'provenance.json', provenance)
    candidates.download_archive(provenance['archive'], output)
    provenance['archive']['verified_local'] = True
    candidate['mcu'] = mcu.download_image(selected, output, open_url=candidates.request)
    candidates.write_json(output / 'candidate.json', candidate)
    candidates.write_json(output / 'provenance.json', provenance)
    candidates.write_selection_summary(Path(os.environ['GITHUB_STEP_SUMMARY']), provenance, mcu_only=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    build = os.getenv('BUILD_NUMBER', '')
    prepare(os.environ['MCU_REVISION'], args.output, build_number=int(build) if build else None,
            channel=os.getenv('BUNDLE_CHANNEL', 'nightly'))


if __name__ == '__main__':
    main()
