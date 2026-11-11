"""Source-layout and deployment boundaries must remain valid after moves."""
import ast

from fone_testing.runtime.paths import AGENTS_ROOT, ALLURE_ASSETS, PACKAGE_ROOT, PROJECT_ROOT


def test_operational_packages_do_not_import_execution_profiles_or_pytest_adapters():
    forbidden = ('fone_testing.execution', 'fone_testing.pytest_plugin', 'pytest')
    for group in ('domains', 'platforms', 'infrastructure'):
        for path in (PACKAGE_ROOT / group).rglob('*.py'):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                names = ([node.module] if isinstance(node, ast.ImportFrom) and node.module
                         else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
                assert not any(name == prefix or name.startswith(prefix + '.')
                               for name in names for prefix in forbidden), path


def test_delivered_agents_are_independent_of_the_host_package():
    for path in AGENTS_ROOT.glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            names = ([node.module] if isinstance(node, ast.ImportFrom) and node.module
                     else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            assert not any(name == 'fone_testing' or name.startswith('fone_testing.') for name in names), path


def test_packaged_resource_locations_resolve_to_the_required_runtime_files():
    for name in ('inventory.py', 'wifi.py', 'workloads.py'):
        assert (AGENTS_ROOT / name).is_file()
    for name in ('generate.mjs', 'allurerc.mjs', 'package.json', 'package-lock.json'):
        assert (ALLURE_ASSETS / name).is_file()
    router = PACKAGE_ROOT / 'infrastructure/equipment/mikrotik/routeros'
    assert all((router / name).is_file() for name in ('control.rsc', 'watchdog.rsc', 'known_hosts'))


def test_product_test_names_are_not_whole_test_steps():
    roots = (PROJECT_ROOT / 'tests/product',)
    for root in roots:
        for path in root.rglob('*.py'):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.FunctionDef) and node.name.startswith('test_'):
                    for decorator in node.decorator_list:
                        if isinstance(decorator, ast.Call):
                            assert ast.unparse(decorator.func) not in ('step', 'allure.step'), (path, node.name)


def test_framework_package_does_not_contain_product_tests_or_import_the_test_tree():
    for path in PACKAGE_ROOT.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert not node.name.startswith('test_'), (path, node.name)
            names = ([node.module] if isinstance(node, ast.ImportFrom) and node.module
                     else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            assert not any(name == 'tests' or name.startswith('tests.') for name in names), path


def _is_step_decorator(decorator):
    return isinstance(decorator, ast.Call) and ast.unparse(decorator.func) in ('step', 'allure.step')


def _opens_step(node):
    """``with reporting.step(...)`` or ``with self.step(...)``."""
    return isinstance(node, ast.With) and any(
        isinstance(item.context_expr, ast.Call) and isinstance(item.context_expr.func, ast.Attribute)
        and item.context_expr.func.attr == 'step' for item in node.items)


def _reports_a_step(function, functions=frozenset()):
    return (any(_is_step_decorator(decorator) for decorator in function.decorator_list)
            or any(_opens_step(node) for node in ast.walk(function))
            or any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in functions
                   for node in ast.walk(function)))


def _step_reporters():
    """Names of the helper functions and component methods whose call reports a step."""
    definitions = []
    for root in (PACKAGE_ROOT, PROJECT_ROOT / 'tests/product'):
        for path in root.rglob('*.py'):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            definitions += [(node, False) for node in tree.body if isinstance(node, ast.FunctionDef)]
            definitions += [(item, True) for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
                            for item in node.body if isinstance(item, ast.FunctionDef)]
    functions, methods = set(), set()
    found = True
    while found:  # A helper that calls a reporting helper reports too.
        found = False
        for node, is_method in definitions:
            names = methods if is_method else functions
            if node.name not in names and _reports_a_step(node, functions):
                names.add(node.name)
                found = True
    return functions, methods - {'step'}


def _product_tests():
    for folder in ('tests/product', 'tests/support'):
        for path in sorted((PROJECT_ROOT / folder).rglob('test_*.py')):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            aliases = {alias.asname: alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                       for alias in node.names if alias.asname}
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name.startswith('test_'):
                    yield f'{path.relative_to(PROJECT_ROOT)}::{node.name}', node, aliases


def test_every_product_test_reports_a_step_from_its_own_body():
    # A fixture's step is recorded in setup, and a cached fixture reports it for
    # the first test only. The test body must describe its own actions and checks.
    functions, methods = _step_reporters()
    silent = []
    for name, test, aliases in _product_tests():
        reported = False
        for node in ast.walk(test):
            if _opens_step(node):
                reported = True
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                reported |= aliases.get(node.func.id, node.func.id) in functions
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                reported |= node.func.attr in methods
            elif isinstance(node, ast.Attribute) and node.attr in methods:
                # An operation selected from a table: {'heap': dut.compute.heap}[check](...).
                reported |= ast.unparse(node).startswith('dut.')
        if not reported:
            silent.append(name)
    assert not silent, 'Tests without a report step of their own: ' + ', '.join(silent)


def test_product_test_assertions_are_inside_report_steps():
    outside = []
    for name, test, _ in _product_tests():
        def visit(node, inside):
            inside = inside or _opens_step(node)
            if isinstance(node, ast.Assert) and not inside:
                outside.append(f'{name}:{node.lineno}')
            for child in ast.iter_child_nodes(node):
                visit(child, inside)
        visit(test, False)
    assert not outside, 'Assertions outside a report step: ' + ', '.join(outside)


def test_public_component_operations_report_steps():
    # A factory whose returned scenario reports each of its own operations.
    factories = {('Profiles', 'scenario')}
    silent = []
    for path in PACKAGE_ROOT.rglob('*.py'):
        for cls in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if not isinstance(cls, ast.ClassDef) or 'Component' not in [ast.unparse(base) for base in cls.bases]:
                continue
            for node in cls.body:
                if (isinstance(node, ast.FunctionDef) and (not node.name.startswith('_') or node.name == '__enter__')
                        and (cls.name, node.name) not in factories and not _reports_a_step(node)):
                    silent.append(f'{path.relative_to(PROJECT_ROOT)}: {cls.name}.{node.name}')
    assert not silent, 'Component operations without a report step: ' + ', '.join(silent)
