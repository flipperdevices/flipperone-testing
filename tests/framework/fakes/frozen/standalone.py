"""Frozen: what a device file started as a file on this machine may see (see the package docstring).

On the DUT a device file runs as a plain file: no ``fone_testing`` package, no
site-packages, nothing beside it but the siblings it is deployed with. Two checks hold
the pins to that: ``foreign_imports`` reads every import of a file, executed or not, and
``STANDALONE_PROBE`` started through the interpreter fake shows what such a file can
import at run time.
"""
import ast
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


def foreign_imports(source, siblings=()):
    """Sorted top-level modules ``source`` imports that are neither standard library nor ``siblings``.

    Every import statement counts wherever it stands (a lazy import in ``__main__`` too), as
    does a call of ``__import__`` or ``import_module``. A relative import is reported as
    ``'<relative>'``, a computed module name as ``'<dynamic>'``.
    """
    allowed = set(sys.stdlib_module_names) | set(siblings)
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.add('<relative>' if node.level else node.module.split('.')[0])
        elif isinstance(node, ast.Call):
            function = node.func
            called = function.id if isinstance(function, ast.Name) else getattr(function, 'attr', None)
            if called in ('__import__', 'import_module'):
                first = node.args[0] if node.args else None
                literal = isinstance(first, ast.Constant) and isinstance(first.value, str)
                found.add(first.value.split('.')[0] if literal else '<dynamic>')
    return sorted(found - allowed)
