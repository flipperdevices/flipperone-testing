"""Read a candidate preparation receipt bound to the current hardware lease."""
from pathlib import Path

from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure
from .assertions import assert_candidate_installation


def installed_linux(initial):
    """Identity fo-lab read from the installed Linux before any write."""
    observed = initial.get('report', {}).get('versions', {}).get('linux', {})
    identity = {key: observed.get(key) for key in ('BUILD_ID', 'kernel', 'profile')}
    if any(not isinstance(value, str) or not value for value in identity.values()):
        raise Failure('fo-lab did not report the identity of the installed Linux')
    return identity


def verified_preparation(candidate, directory, lease):
    directory = Path(directory)
    binding = read_json(directory / 'lease-summary.json')
    if (not isinstance(binding.get('lease'), str) or not binding['lease']
            or binding['lease'] != lease.get('lease')):
        raise Failure('Prepared candidate belongs to a different or unknown lease')
    prepared = read_json(directory / 'prepared.json')
    initial = read_json(directory / 'initial.json')
    original_linux = installed_linux(initial) if 'linux' not in candidate else None
    assert_candidate_installation(candidate, prepared, original_linux)
    return initial, prepared, binding
