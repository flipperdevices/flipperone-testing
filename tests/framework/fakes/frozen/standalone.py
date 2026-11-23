"""Frozen: what a device file started as a file on this machine may see (see the package docstring).

On the DUT a device file runs as a plain file: no ``fone_testing`` package, no
site-packages, nothing beside it but the siblings it is deployed with. Two checks hold
the pins to that: ``foreign_imports`` reads every import of a file, executed or not, and
``STANDALONE_PROBE`` started through the interpreter fake shows what such a file can
import at run time.
"""
import ast
from pathlib import Path
import sys


# Absolute device paths the interpreter fake moves into the fake root.
REMAP_PREFIXES = ('/etc', '/proc', '/run', '/sys', '/var/tmp')

# Started as a file in place of a device file; prints what it could import as one JSON line.
STANDALONE_PROBE = r'''import importlib.util
import json
import sys

visible = [name for name in ("fone_testing", "tests", "pytest", "allure", "allure_commons")
           if importlib.util.find_spec(name) is not None]
print(json.dumps({"visible": visible, "site": "site" in sys.modules}))
'''


# Standard-library modules this host may still have that the DUT's Python 3.13 no longer
# ships (PEP 594 and earlier removals). A device file may import neither.
REMOVED_IN_3_13 = frozenset({
    'aifc', 'asynchat', 'asyncore', 'audioop', 'cgi', 'cgitb', 'chunk', 'crypt', 'distutils', 'imghdr', 'imp',
    'lib2to3', 'mailcap', 'msilib', 'nis', 'nntplib', 'ossaudiodev', 'pipes', 'smtpd', 'sndhdr', 'spwd',
    'sunau', 'telnetlib', 'uu', 'xdrlib',
})
# What a device file may import beside its delivered siblings: modules of this host's
# standard library that Python 3.13 still has.
DUT_STDLIB = frozenset(sys.stdlib_module_names) - REMOVED_IN_3_13
# Calls that import or run code chosen at run time; device files use none of them today.
DYNAMIC_CALLS = frozenset({'__import__', 'import_module', 'exec', 'eval'})


def foreign_imports(source, siblings=()):
    """Sorted top-level modules ``source`` imports that are neither in ``DUT_STDLIB`` nor ``siblings``.

    Every import statement counts wherever it stands (a lazy import in ``__main__`` too). A
    relative import is reported as ``'<relative>'``. Any way to import or run code chosen at
    run time is reported as ``'<dynamic>'``: a call of ``__import__``, ``import_module``,
    ``exec`` or ``eval`` by any name, and any import of ``import_module`` (aliased or not).
    """
    allowed = DUT_STDLIB | set(siblings)
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.add('<relative>' if node.level else node.module.split('.')[0])
            if any(alias.name in DYNAMIC_CALLS for alias in node.names):
                found.add('<dynamic>')
        elif isinstance(node, ast.Call):
            function = node.func
            called = function.id if isinstance(function, ast.Name) else getattr(function, 'attr', None)
            if called in DYNAMIC_CALLS:
                found.add('<dynamic>')
    return sorted(found - allowed)


def closure_differences(delivered, closure):
    """How the files the host delivers to run a device file differ from its declared closure; [] if not.

    ``delivered`` maps delivered paths to their bytes (the host may rename the file itself);
    ``closure`` is the device file followed by the siblings it may import. Exactly one
    top-level delivered ``.py`` file must be the device file, and the other top-level ``.py``
    files must be exactly the declared siblings, byte for byte.
    """
    main, *siblings = (Path(path) for path in closure)
    python = {name: data for name, data in delivered.items() if name.endswith('.py') and '/' not in name}
    mains = [name for name, data in python.items() if data == main.read_bytes()]
    problems = [] if len(mains) == 1 else [f'{main.name} is delivered {len(mains)} times: {sorted(python)}']
    delivered_siblings = {name: data for name, data in python.items() if name not in mains}
    declared = {path.name: path.read_bytes() for path in siblings}
    if delivered_siblings != declared:
        problems.append(f'delivered siblings {sorted(delivered_siblings)} are not the declared {sorted(declared)}')
    return problems
