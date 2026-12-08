"""Gate the MCU unit step on verified preparation from this same lease."""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.product.firmware.preparation import verified_preparation
from fone_testing.infrastructure.lab.lease import read_lease
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate-dir', type=Path, required=True)
    parser.add_argument('--prepared-dir', type=Path, required=True)
    args = parser.parse_args()
    try:
        verified_preparation(read_json(args.candidate_dir / 'candidate.json'), args.prepared_dir, read_lease())
    except (OSError, ValueError, AssertionError, Failure) as error:
        parser.exit(1, 'MCU units blocked by incomplete preparation: ' + str(error) + '\n')
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as stream:
        stream.write('ready=true\n')


if __name__ == '__main__':
    main()
