"""A frozen module still holds exactly what its file defines: no adapter rebound one of its names."""
import builtins
from pathlib import Path
import types


def _same(live, fresh, module):
    """``live`` (from the imported module) is what a fresh run of the file gives as ``fresh``."""
    if isinstance(fresh, types.FunctionType) and fresh.__module__ == module.__name__:
        # A function of the frozen file: the same code and defaults, still resolving the frozen globals.
        # Code objects compare their de-optimised instructions, constants and names.
        return (isinstance(live, types.FunctionType) and live.__globals__ is vars(module)
                and live.__code__ == fresh.__code__
                and _same(live.__defaults__, fresh.__defaults__, module)
                and _same(live.__kwdefaults__, fresh.__kwdefaults__, module))
    if isinstance(fresh, (tuple, list)):
        return (type(live) is type(fresh) and len(live) == len(fresh)
                and all(_same(left, right, module) for left, right in zip(live, fresh)))
    if isinstance(fresh, dict):
        return (type(live) is type(fresh) and live.keys() == fresh.keys()
                and all(_same(live[key], fresh[key], module) for key in fresh))
    if isinstance(fresh, (types.ModuleType, type, types.FunctionType, types.BuiltinFunctionType)):
        # Imported modules, classes and functions: the very same object.
        return live is fresh
    return type(live) is type(fresh) and live == fresh


def rebound_names(module):
    """Sorted names of ``module`` whose value differs from a fresh run of its file."""
    path = Path(module.__file__)
    fresh = {'__name__': module.__name__, '__file__': module.__file__, '__builtins__': builtins}
    exec(compile(path.read_bytes(), module.__file__, 'exec', dont_inherit=True), fresh)
    live = vars(module)
    # Importing a submodule binds it on its package; that is not a name the file defines.
    submodules = {name for name, value in live.items()
                  if isinstance(value, types.ModuleType) and value.__name__ == module.__name__ + '.' + name}
    names = {name for name in [*live, *fresh] if not name.startswith('__') and name not in submodules}
    return sorted(name for name in names
                  if name not in live or name not in fresh or not _same(live[name], fresh[name], module))
