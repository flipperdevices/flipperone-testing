"""The only way tests load scenario files: the DUT's import path.

On the DUT ``python3 <dir>/<file>`` puts the scenario directory first on sys.path and a
scenario imports its siblings by their top-level names. Tests do the same, so there is one
module object per name and a patch on ``profiles`` is the one ``user_update`` sees.
"""
import importlib
import importlib.util
import sys

from fone_testing.platforms.linux.scenarios import scenario_file


def _on_path(name):
    path = scenario_file(name)
    directory = str(path.parent)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    return path


def load(name):
    """The shared module of scenario ``name``, imported as python3 on the DUT imports it."""
    _on_path(name)
    return importlib.import_module(name)


def fresh(name):
    """A private module of scenario ``name``, not in sys.modules; its siblings are the shared modules."""
    path = _on_path(name)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
