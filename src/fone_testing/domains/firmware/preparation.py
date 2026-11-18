"""Read a candidate preparation receipt bound to the current hardware lease."""
from pathlib import Path

from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure
from .contracts import check_prepare, check_mcu_prepare


def verified_preparation(candidate, directory, lease):
    directory = Path(directory)
    binding = read_json(directory / 'lease-summary.json')
    if (not isinstance(binding.get('lease'), str) or not binding['lease']
            or binding['lease'] != lease.get('lease')):
        raise Failure('Prepared candidate belongs to a different or unknown lease')
    prepared = read_json(directory / 'prepared.json')
    check_prepare(candidate, prepared)
    check_mcu_prepare(candidate, prepared)
    initial = read_json(directory / 'initial.json')
    return initial, prepared, binding
