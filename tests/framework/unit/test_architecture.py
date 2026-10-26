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
