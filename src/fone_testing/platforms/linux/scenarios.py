"""Scenario files of the DUT, as the host finds them.

This module is the only reader of SCENARIOS_ROOT: every host path to a scenario file and
the set of files delivered with it come from here, so a scenario that imports a sibling
cannot be started without it.
"""
import re

from fone_testing.runtime.paths import SCENARIOS_ROOT

# Declared siblings delivered with a scenario; every other scenario imports only the
# standard library.
SIBLINGS = {'user_update': ('profiles', 'profile_features')}

_NAME = re.compile(r'_?[a-z][a-z0-9_]*')


def scenario_file(name):
    """The host path of scenario ``name``; a ValueError for a malformed or unknown name."""
    if not _NAME.fullmatch(name):
        raise ValueError(f'invalid scenario name {name!r}')
    path = SCENARIOS_ROOT / (name + '.py')
    if not path.is_file():
        raise ValueError(f'no scenario file {path.name}')
    return path


def closure(name):
    """The files delivered to run scenario ``name``: its own file first, then its declared siblings."""
    return (scenario_file(name), *(scenario_file(sibling) for sibling in SIBLINGS.get(name, ())))
