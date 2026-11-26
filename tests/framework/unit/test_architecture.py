"""Source-layout and deployment boundaries must remain valid after moves."""
import ast
import importlib.util
from pathlib import Path
import re
import shutil
import sys

import pytest

from fone_testing.platforms.linux.scenarios import SIBLINGS
from fone_testing.runtime.paths import AGENTS_ROOT, ALLURE_ASSETS, PACKAGE_ROOT, PROJECT_ROOT, SCENARIOS_ROOT
from tests.framework.fakes.frozen.standalone import foreign_imports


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
    for path in (*AGENTS_ROOT.glob('*.py'), *SCENARIOS_ROOT.rglob('*.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            names = ([node.module] if isinstance(node, ast.ImportFrom) and node.module
                     else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            assert not any(name == 'fone_testing' or name.startswith('fone_testing.') for name in names), path


def test_packaged_resource_locations_resolve_to_the_required_runtime_files():
    for name in ('inventory.py', 'user_update_control.py'):
        assert (AGENTS_ROOT / name).is_file()
    for name in ('wifi.py', 'network_link.py', 'profiles.py', 'user_update.py'):
        assert (SCENARIOS_ROOT / name).is_file()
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


def _string_constants(path):
    """String constants of a module, without the values of ``host_verdict=`` (a verdict name, not a command)."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    verdicts = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.keyword) and node.arg == 'host_verdict'}
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in verdicts]


def test_only_the_tools_layer_names_the_moved_workload_tools():
    # The host builds every tool argv in one place; the DUT launcher knows no tool.
    # The bundle builder lists the tools it copies. iperf3 is also the host's own client.
    allowed = {'stress-ng': {'platforms/linux/tools.py', 'infrastructure/builds/workloads.py'},
               'memtester': {'platforms/linux/tools.py', 'infrastructure/builds/workloads.py'},
               '--one-off': {'platforms/linux/tools.py'}}
    found = []
    for path in sorted(PACKAGE_ROOT.rglob('*.py')):
        module = path.relative_to(PACKAGE_ROOT).as_posix()
        found += [f'{module}: {value}' for value in _string_constants(path)
                  if value in allowed and module not in allowed[value]]
    assert not found, 'Workload tools named outside platforms/linux/tools.py: ' + ', '.join(found)


# The name the deleted device runner was delivered under. Tests are not scanned: a pinned
# test keeps it as synthetic argv data (D-07).
RUNNER_NAME = 'dut_runner'
# The two family files split into one file per scenario (Phase 7). Tests are not scanned
# either: the frozen signal pin names them, and its adapter maps them to the split files.
REMOVED_NAMES = ('product_features', 'profile_features')


def removed_device_file_mentions(roots):
    """``file:line`` of every mention of a removed device file in the ``*.py`` and ``*.md`` files under ``roots``.

    RUNNER_NAME and REMOVED_NAMES, comments included; a line is reported once.
    """
    found = []
    for root in roots:
        for path in sorted(Path(root).rglob('*')):
            if path.suffix in ('.py', '.md') and path.is_file():
                lines = path.read_text(encoding='utf-8').splitlines()
                found += [f'{path.relative_to(Path(root).parent).as_posix()}:{number}'
                          for number, line in enumerate(lines, 1)
                          if any(name in line for name in (RUNNER_NAME, *REMOVED_NAMES))]
    return found


def test_no_removed_device_file_name_in_the_product():
    # Stages are scenario files started through dut.workloads, and the two family files are
    # one file per scenario now; nothing in the product or its documentation may name,
    # deliver or describe the files they replaced.
    assert removed_device_file_mentions([PROJECT_ROOT / 'src', PROJECT_ROOT / 'docs']) == []


def _append(path, line):
    """Append ``line`` to ``path``; the line number it lands on."""
    text = path.read_text(encoding='utf-8')
    path.write_text(text + '\n' + line + '\n', encoding='utf-8')
    return len(text.splitlines()) + 2


def test_the_removed_name_rule_finds_each_mention(tmp_path):
    src, docs = tmp_path / 'src', tmp_path / 'docs'
    shutil.copytree(PROJECT_ROOT / 'src', src, ignore=shutil.ignore_patterns('__pycache__', '*.egg-info'))
    shutil.copytree(PROJECT_ROOT / 'docs', docs)
    assert removed_device_file_mentions([src, docs]) == []
    tools = src / 'fone_testing/platforms/linux/tools.py'
    source = tools.read_text(encoding='utf-8')
    tools.write_text(source.replace('"""The workload tools', f'"""The workload tools and {RUNNER_NAME}.py', 1),
                     encoding='utf-8')
    product, profile = REMOVED_NAMES
    package = src / 'fone_testing/scenarios/__init__.py'
    source = package.read_text(encoding='utf-8')
    package.write_text(source.replace('"""Scenario files', f'"""Scenario files, once {product}.py,', 1),
                       encoding='utf-8')
    runner_line = _append(docs / 'reference/dut-api.md', f'The stages once ran in `{RUNNER_NAME}.py`.')
    profile_line = _append(docs / 'reference/result-contract.md', f'Profiles once ran in `{profile}.py`.')
    assert removed_device_file_mentions([src, docs]) == ['src/fone_testing/platforms/linux/tools.py:1',
                                                         'src/fone_testing/scenarios/__init__.py:1',
                                                         f'docs/reference/dut-api.md:{runner_line}',
                                                         f'docs/reference/result-contract.md:{profile_line}']


def _literal(path, name):
    """The literal value a module assigns to ``name`` at its top level, read from source."""
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name
                                                for target in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f'{path.name} assigns no {name}')


def collect_offers(directory):
    """``file:line`` of every ``'collect'`` string and every function named ``collect`` in the scenario files of ``directory``."""
    found = []
    for path in sorted(Path(directory).glob('*.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if (isinstance(node, ast.Constant) and node.value == 'collect'
                    or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == 'collect'):
                found.append(f'{path.name}:{node.lineno}')
    return found


def test_the_device_runner_and_its_collect_stage_are_gone():
    # The runner's last stage listed results/; Suite.collect archives them on the host.
    assert not (AGENTS_ROOT / 'workloads.py').exists()
    stages = _literal(PACKAGE_ROOT / 'platforms/linux/workloads.py', 'STAGES')
    assert 'collect' not in stages and 'collect' not in _literal(SCENARIOS_ROOT / 'launcher.py', 'LAUNCH_STAGES')
    assert collect_offers(SCENARIOS_ROOT) == []


@pytest.mark.parametrize('source', ["ACTIONS = ('collect',)", 'def collect(output):\n    return []'])
def test_the_collect_rule_finds_an_offer(tmp_path, source):
    for path in SCENARIOS_ROOT.glob('*.py'):
        shutil.copyfile(path, tmp_path / path.name)
    with (tmp_path / 'health.py').open('a') as stream:
        stream.write('\n\n' + source + '\n')
    found = collect_offers(tmp_path)
    assert len(found) == 1 and found[0].startswith('health.py:')


def test_tool_builders_are_not_components():
    # A builder only returns a command; the operation that runs it reports the steps.
    tree = ast.parse((PACKAGE_ROOT / 'platforms/linux/tools.py').read_text(encoding='utf-8'))
    classes = {node.name: [ast.unparse(base) for base in node.bases]
               for node in tree.body if isinstance(node, ast.ClassDef)}
    assert {'Tools', 'StressNg', 'Memtester', 'Iperf3'} <= set(classes)
    assert classes['Tools'] == ['Component']
    components = [name for name, bases in classes.items()
                  if name != 'Tools' and any(base.split('.')[-1] == 'Component' for base in bases)]
    assert not components, 'Tool builders that are components: ' + ', '.join(components)


def test_public_component_operations_report_steps():
    # A factory whose returned scenario reports each of its own operations. The scenario runner's
    # steps are the transport's ``Command <label>`` steps (``start``'s too); its caller names the operation.
    # Its request-file check never reaches the DUT.
    factories = {('Profiles', 'scenario'), ('Scenarios', 'run'), ('Scenarios', 'start'),
                 ('Scenarios', 'refuse_request_file'),
                 # A builder and the guards' recovery; their steps are the transport's.
                 ('Scenarios', 'command'), ('Scenarios', 'recover'),
                 # The envelope parser; its steps are the scenario's replayed journal.
                 ('Scenarios', 'reply')}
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


def scenario_import_problems(directory, siblings):
    """``{file name: foreign imports}`` of the scenario files in ``directory``; empty when all are clean.

    On the DUT a scenario file can import only the standard library of its Python and the
    siblings delivered with it (``siblings``: {scenario stem: sibling stems}).
    """
    problems = {}
    for path in sorted(Path(directory).glob('*.py')):
        if path.name != '__init__.py':
            found = foreign_imports(path.read_text(encoding='utf-8'), siblings.get(path.stem, ()))
            if found:
                problems[path.name] = found
    return problems


def test_scenario_files_import_only_the_standard_library_and_their_declared_siblings():
    assert len(list(SCENARIOS_ROOT.glob('*.py'))) > 2
    assert scenario_import_problems(SCENARIOS_ROOT, SIBLINGS) == {}


def test_the_device_import_rule_fails_when_a_host_package_import_is_added(tmp_path):
    for path in SCENARIOS_ROOT.glob('*.py'):
        shutil.copyfile(path, tmp_path / path.name)
    assert scenario_import_problems(tmp_path, SIBLINGS) == {}
    with (tmp_path / 'profiles.py').open('a') as stream:
        stream.write('\n\ndef later():\n    from fone_testing.runtime import paths\n    return paths\n')
    with (tmp_path / 'user_update.py').open('a') as stream:
        stream.write('\nimport fone_testing\n')
    assert scenario_import_problems(tmp_path, SIBLINGS) == {'profiles.py': ['fone_testing'],
                                                           'user_update.py': ['fone_testing']}


# Started without a delivered sibling: wifi.py as the self-contained copy the rollback timer
# runs, network_link.py by the link listeners, and every agents/linux file sent as source.
# user_update_control.py also travels over the UART, whose line bound is pinned by
# test_console_recovery.py::test_shipping_shutdown_probe_fits_the_tty_bound.
def self_contained_files():
    return [SCENARIOS_ROOT / 'wifi.py', SCENARIOS_ROOT / 'network_link.py',
            *sorted(path for path in AGENTS_ROOT.glob('*.py') if path.name != '__init__.py')]


def test_the_self_contained_set_imports_no_sibling():
    files = self_contained_files()
    assert {'inventory.py', 'user_update_control.py'} <= {path.name for path in files}
    for path in files:
        assert foreign_imports(path.read_text(encoding='utf-8')) == [], path
        assert path.stem not in SIBLINGS, path


def test_declared_siblings_exist_and_are_imported():
    for scenario, siblings in SIBLINGS.items():
        source = (SCENARIOS_ROOT / (scenario + '.py')).read_text(encoding='utf-8')
        for sibling in siblings:
            assert (SCENARIOS_ROOT / (sibling + '.py')).is_file(), sibling
            # Not a standard-library name, so foreign_imports without siblings reports it.
            assert sibling in foreign_imports(source), (scenario, sibling)


def stdlib_named(directory):
    """Device files in ``directory`` whose stem would shadow a standard-library module for its neighbours."""
    return sorted(path.name for path in Path(directory).glob('*.py')
                  if not path.name.startswith('__') and path.stem in sys.stdlib_module_names)


def test_no_device_file_is_named_like_a_standard_library_module():
    assert stdlib_named(SCENARIOS_ROOT) == []
    assert stdlib_named(AGENTS_ROOT) == []


# A scenario exits 0 (passed), 1 (failed) or 2 (refused), and the host's parser accepts no
# other code with an envelope. This also keeps the guards' codes free: the delivery check
# (96, 97) execs the bundle check (95), which execs the scenario, so the host could not tell a
# scenario's own 95 or 97 from a guard's and would deliver and run it a second time.
SCENARIO_EXITS = frozenset({0, 1, 2})
EXITS = frozenset({'exit', '_exit', 'quit', 'SystemExit'})
# The functions whose return value is the process status: a scenario's main and the helpers' serve,
# plus every function a stage file hands to _watchdog.serve (its ``run``).
STATUS_FUNCTIONS = frozenset({'main', 'serve'})


def _own_nodes(function):
    """The nodes of ``function`` itself, not of the functions or classes defined inside it."""
    stack = list(function.body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))


def _own_returns(function):
    """The return statements of ``function`` itself, not of the functions defined inside it."""
    return [node for node in _own_nodes(function) if isinstance(node, ast.Return)]


def _status_values(value):
    """The expressions a returned status can be: the first item of a ``(code, reply)`` pair, both arms of ``a if c else b``."""
    if isinstance(value, ast.Tuple) and value.elts:
        return _status_values(value.elts[0])
    if isinstance(value, ast.IfExp):
        return _status_values(value.body) + _status_values(value.orelse)
    return [value] if value is not None else []


def _served(tree):
    """Names of the functions a file hands to ``_watchdog.serve``, whose return is the stage's exit code."""
    return {argument.id for node in ast.walk(tree) if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute) and node.func.attr == 'serve'
            and isinstance(node.func.value, ast.Name) and node.func.value.id == '_watchdog'
            for argument in [*node.args, *(keyword.value for keyword in node.keywords)]
            if isinstance(argument, ast.Name)}


def scenario_exits(directory):
    """``file:line`` of every constant exit code outside SCENARIO_EXITS in the scenario files of ``directory``.

    Arguments of exit, sys.exit, os._exit, quit and SystemExit anywhere, and what the status
    functions return: main, serve and the functions handed to ``_watchdog.serve``. A
    returned constant counts, the first item of a returned ``(code, reply)`` pair, both arms
    of a conditional, and every constant the function itself assigns to a name it returns.
    """
    found = []
    for path in sorted(Path(directory).glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        served = _served(tree)
        values = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _called(node) in EXITS:
                values += [value for argument in node.args[:1] for value in _status_values(argument)]
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (node.name in STATUS_FUNCTIONS
                                                                               or node.name in served):
                returned = [value for statement in _own_returns(node) for value in _status_values(statement.value)]
                names = {value.id for value in returned if isinstance(value, ast.Name)}
                values += returned
                values += [value for assign in _own_nodes(node) if isinstance(assign, ast.Assign)
                           and any(isinstance(target, ast.Name) and target.id in names for target in assign.targets)
                           for value in _status_values(assign.value)]
        found += [f'{path.name}:{value.lineno}' for value in values if isinstance(value, ast.Constant)
                  and type(value.value) is int and value.value not in SCENARIO_EXITS]
    return found


def test_scenario_files_exit_only_0_1_or_2():
    assert scenario_exits(SCENARIOS_ROOT) == []


@pytest.mark.parametrize('source', ['raise SystemExit(97)', 'import sys\nsys.exit(96)', 'exit(97)',
                                    'import os\nos._exit(96)', 'def main():\n    return 97',
                                    'import sys\nsys.exit(95)', 'def main():\n    return 95',
                                    'def main():\n    return 3', 'raise SystemExit(124)', 'import sys\nsys.exit(97)',
                                    'import os\nos._exit(95)', 'def serve(argv):\n    return 3, "{}"'])
def test_the_exit_rule_finds_each_form(tmp_path, source):
    for path in SCENARIOS_ROOT.glob('*.py'):
        shutil.copyfile(path, tmp_path / path.name)
    with (tmp_path / 'wifi.py').open('a') as stream:
        stream.write('\n\n' + source + '\n')
    found = scenario_exits(tmp_path)
    assert len(found) == 1 and found[0].startswith('wifi.py:')


@pytest.mark.parametrize(('name', 'before', 'after'), [
    # A status held in a name the status function returns.
    ('_panel.py', '            code = 1\n', '            code = 97\n'),
    ('network_link.py', '        code = 2\n', '        code = 96\n'),
    # The run a stage file hands to _watchdog.serve, returned directly and in a conditional.
    ('health.py', '        return 2\n', '        return 97\n'),
    ('kselftest.py', 'return 2 if isinstance(exc, _watchdog.Refused) else 1',
     'return 2 if isinstance(exc, _watchdog.Refused) else 97'),
], ids=['serve-name', 'main-name', 'served-run', 'served-run-conditional'])
def test_the_exit_rule_finds_a_status_that_is_not_a_returned_constant(tmp_path, name, before, after):
    for path in SCENARIOS_ROOT.glob('*.py'):
        shutil.copyfile(path, tmp_path / path.name)
    source = (tmp_path / name).read_text(encoding='utf-8')
    assert source.count(before) == 1
    (tmp_path / name).write_text(source.replace(before, after), encoding='utf-8')
    found = scenario_exits(tmp_path)
    assert len(found) == 1 and found[0].startswith(name + ':')


def test_the_exit_rule_reads_only_the_status_functions_own_returns(tmp_path):
    # A helper's count, a nested function's, or a name main does not return is not a process status.
    (tmp_path / 'probe.py').write_text('def count():\n    return 3\n\n\ndef main():\n    def inner():\n'
                                       '        return 5\n    tries = 4\n    return 0\n', encoding='utf-8')
    assert scenario_exits(tmp_path) == []


# The only places a scenario's failed envelope may be collected instead of raised: the Wi-Fi
# session writes every reply to wifi-*.json and attaches it before its verdict (D-08).
COLLECTING_SITES = ['domains/networking/wifi/client.py:WifiClient._agent',
                    'domains/networking/wifi/client.py:WifiClient._exchange',
                    'domains/networking/wifi/client.py:WifiClient._scenario']
# The runner forwards its caller's check to its own parser.
RUNNER_PATH = 'platforms/linux/scenarios.py'


def _ends_in_scenarios(receiver, aliases):
    """True for ``….scenarios`` and for a local name bound to one (``scenarios = ctx.dut.scenarios``)."""
    return (isinstance(receiver, ast.Attribute) and receiver.attr == 'scenarios'
            or isinstance(receiver, ast.Name) and (receiver.id == 'scenarios' or receiver.id in aliases))


def _not_true(value):
    return not (isinstance(value, ast.Constant) and value.value is True)


def _spread_checks(value, functions):
    """True when a ``**`` argument carries a check that is not True: a dict literal, ``dict(...)``, or
    what a function of the same module returns as either."""
    if isinstance(value, ast.Dict):
        return any(isinstance(key, ast.Constant) and key.value == 'check' and _not_true(item)
                   for key, item in zip(value.keys, value.values))
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
        if value.func.id == 'dict':
            return any(keyword.arg == 'check' and _not_true(keyword.value) for keyword in value.keywords)
        function = functions.get(value.func.id)
        return function is not None and any(_spread_checks(returned.value, {}) for returned in _own_returns(function))
    return False


def _collects(call, aliases, functions=None):
    """True when ``call`` is a scenario call whose check is anything but the default True.

    ``functions`` (the module's own functions by name) lets a spread ``**options(...)`` count too.
    """
    if not isinstance(call.func, ast.Attribute):
        return False
    scenario_call = (call.func.attr in ('run', 'reply') and _ends_in_scenarios(call.func.value, aliases)
                     # Only Started.result takes a check.
                     or call.func.attr == 'result')
    return scenario_call and any(keyword.arg == 'check' and _not_true(keyword.value)
                                 or keyword.arg is None and _spread_checks(keyword.value, functions or {})
                                 for keyword in call.keywords)


def collected_scenario_calls(package):
    """``<module>:<Class>.<function>`` of every scenario call under ``package`` whose check is not True.

    A scenario call is ``run`` or ``reply`` on the runner and ``result`` on a started scenario.
    """
    found = []
    for path in sorted(Path(package).rglob('*.py')):
        module = path.relative_to(package).as_posix()
        if module == RUNNER_PATH:
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'))
        functions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        owners = [(None, node) for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        owners += [(cls.name, node) for cls in ast.walk(tree) if isinstance(cls, ast.ClassDef)
                   for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for owner, function in owners:
            aliases = {target.id for node in ast.walk(function) if isinstance(node, ast.Assign)
                       and _ends_in_scenarios(node.value, ()) for target in node.targets
                       if isinstance(target, ast.Name)}
            name = function.name if owner is None else f'{owner}.{function.name}'
            found += [f'{module}:{name}' for node in ast.walk(function)
                      if isinstance(node, ast.Call) and _collects(node, aliases, functions)]
    return sorted(found)


def test_only_the_wifi_recording_sites_collect_a_failed_scenario_reply():
    assert collected_scenario_calls(PACKAGE_ROOT) == COLLECTING_SITES


@pytest.mark.parametrize(('module', 'before', 'after'), [
    ('applications/mediabox.py', "sudo=False, attach='Kodi '", "sudo=False, check=False, attach='Kodi '"),
    # Through a local alias of the runner, and with a check that is not the constant True.
    ('profiles/user_update.py', 'private_mount=True, attach=title, failure',
     'private_mount=True, check=0, attach=title, failure'),
    ('networking/links/client.py', "server = listener.result(8)['value']",
     "server = listener.result(8, check=False)['value']"),
    # A check spread in with ** from a dict literal or from a function of the module (A01).
    ('applications/mediabox.py', "sudo=False, attach='Kodi '", "sudo=False, **{'check': False}, attach='Kodi '"),
    ('applications/mediabox.py', "sudo=False, attach='Kodi '", "sudo=False, **dict(check=False), attach='Kodi '"),
    ('../platforms/linux/workloads.py', "return {'attach': 'DUT workload result',",
     "return {'check': False, 'attach': 'DUT workload result',"),
], ids=['run', 'alias', 'result', 'spread-literal', 'spread-dict', 'spread-function'])
def test_the_collecting_rule_finds_a_new_site(tmp_path, module, before, after):
    package = tmp_path / 'fone_testing'
    shutil.copytree(PACKAGE_ROOT, package, ignore=shutil.ignore_patterns('__pycache__'))
    path = package / 'domains' / module
    source = path.read_text(encoding='utf-8')
    assert source.count(before) == 1
    path.write_text(source.replace(before, after), encoding='utf-8')
    added = sorted(set(collected_scenario_calls(package)) - set(COLLECTING_SITES))
    relative = path.resolve().relative_to(package.resolve()).as_posix()
    assert added and all(site.startswith(relative + ':') for site in added), added


# One reply parser: the scenario runner, the agent readers (inventory and the user-update
# drain, which are no scenarios), the tolerant lease fact of a stage step (D-06) and the
# reserved network peer: the lab peer answers with its own helper's flat object, not with the
# network_link.py source it is sent, so its reply is no envelope (Nightly 45719639131).
REPLY_READERS = ['domains/networking/links/client.py', 'domains/profiles/user_update.py', 'platforms/linux/client.py',
                 'platforms/linux/scenarios.py', 'platforms/linux/workloads.py']


def reply_readers(package):
    """Modules under ``package`` that import ``json_reply`` or reach it as an attribute."""
    readers = []
    for path in sorted(Path(package).rglob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        if any(isinstance(node, ast.ImportFrom) and any(alias.name == 'json_reply' for alias in node.names)
               or isinstance(node, ast.Attribute) and node.attr == 'json_reply' for node in ast.walk(tree)):
            readers.append(path.relative_to(package).as_posix())
    return readers


def test_one_reply_parser_reads_scenario_replies():
    assert reply_readers(PACKAGE_ROOT) == REPLY_READERS


@pytest.mark.parametrize('source', ['from fone_testing.infrastructure.transports.commands import json_reply\n',
                                    'from fone_testing.infrastructure.transports import commands\n'
                                    'READ = commands.json_reply\n'], ids=['import', 'attribute'])
def test_the_parser_rule_finds_a_second_reader(tmp_path, source):
    package = tmp_path / 'fone_testing'
    shutil.copytree(PACKAGE_ROOT, package, ignore=shutil.ignore_patterns('__pycache__'))
    with (package / 'domains/applications/operations.py').open('a') as stream:
        stream.write('\n\n' + source)
    assert sorted(set(reply_readers(package)) - set(REPLY_READERS)) == ['domains/applications/operations.py']


def _helper(name):
    return name.startswith('_') and not name.startswith('__')


def helper_name_imports(directory):
    """``file:line`` of every ``from _<helper> import ...`` and every bound copy ``x = _<helper>.<name>``.

    A scenario file reaches a helper (``_watchdog``, ``_panel``) only as ``_<helper>.<name>``:
    a bound copy of ``lease_armed`` or ``JOURNAL`` would miss the helper's own updates and
    patches, so a disarmed lease would leave the load running after the SSH session is lost,
    and a test patch of ``_panel`` would not reach the scenario that copied the name.
    ``__future__`` is no helper; a call such as ``_panel.Panel()`` is no copy.
    """
    found = []
    for path in sorted(Path(directory).glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        helpers = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                   for alias in node.names if _helper(alias.name)}
        found += [f'{path.name}:{node.lineno}' for node in ast.walk(tree)
                  if isinstance(node, ast.ImportFrom) and node.module and _helper(node.module)
                  or isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Attribute)
                  and isinstance(node.value.value, ast.Name) and node.value.value.id in helpers]
    return found


def test_scenario_files_reach_their_helpers_by_attribute():
    assert helper_name_imports(SCENARIOS_ROOT) == []


@pytest.mark.parametrize('name, line', [('launcher.py', 'from _watchdog import STOP'),
                                        ('flipctl_frame.py', 'from _panel import Panel'),
                                        # Bound copies, at module level and inside a function.
                                        ('flipctl_frame.py', 'step = _panel.step'),
                                        ('launcher.py', 'def armed():\n    armed = _watchdog.lease_armed\n'
                                                        '    return armed'),
                                        ('linux_update.py', 'JOURNAL: list = _profile_volume.JOURNAL')])
def test_the_helper_rule_finds_a_name_import(tmp_path, name, line):
    for path in SCENARIOS_ROOT.glob('*.py'):
        shutil.copyfile(path, tmp_path / path.name)
    with (tmp_path / name).open('a') as stream:
        stream.write('\n\n' + line + '\n')
    found = helper_name_imports(tmp_path)
    assert len(found) == 1 and found[0].startswith(name + ':')


def _reads_root(tree, root, directory):
    """True when a module names the path constant ``root`` or joins a path with ``directory``."""
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id == root
                or isinstance(node, ast.Attribute) and node.attr == root
                or isinstance(node, ast.alias) and root in (node.name, node.asname)):
            return True
        if (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Constant)
                and isinstance(node.right.value, str) and node.right.value.split('/')[0] == directory):
            return True
        # root.joinpath('scenarios', …) is the same join.
        if (isinstance(node, ast.Call) and _called(node) == 'joinpath' and node.args
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                and node.args[0].value.split('/')[0] == directory):
            return True
    return False


def _reads_scenarios_root(tree):
    return _reads_root(tree, 'SCENARIOS_ROOT', 'scenarios')


def test_only_user_update_removes_delivered_scenario_files():
    # Removal stays per user-update case, of what it delivered (D-07); a run-wide removal of
    # scenarios/ is deferred (FUT-04).
    callers = sorted(path.relative_to(PACKAGE_ROOT).as_posix() for path in PACKAGE_ROOT.rglob('*.py')
                     if any(isinstance(node, ast.Attribute) and node.attr == 'remove'
                            and isinstance(node.value, ast.Attribute) and node.value.attr == 'scenarios'
                            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8')))))
    assert callers == ['domains/profiles/user_update.py']


def test_only_the_scenario_runner_reads_the_scenarios_root():
    # Every host path to a scenario file comes from platforms/linux/scenarios.py, so a
    # scenario cannot be started or delivered without its declared siblings.
    readers = sorted(path.relative_to(PACKAGE_ROOT).as_posix() for path in PACKAGE_ROOT.rglob('*.py')
                     if _reads_scenarios_root(ast.parse(path.read_text(encoding='utf-8'))))
    assert readers == ['platforms/linux/scenarios.py', 'runtime/paths.py']


def test_only_named_modules_read_the_agents_root():
    # The programs sent as source (D-03): inventory and the user-update control probe. A scenario
    # is never read from there, and the tool bundle carries no device program.
    readers = sorted(path.relative_to(PACKAGE_ROOT).as_posix() for path in PACKAGE_ROOT.rglob('*.py')
                     if _reads_root(ast.parse(path.read_text(encoding='utf-8')), 'AGENTS_ROOT', 'agents'))
    assert readers == ['domains/profiles/user_update.py', 'platforms/linux/client.py', 'runtime/paths.py']


# The network peer is no DUT: links/client.py sends it network_link.py as source (D-03). The
# user-update control probe is sent as source from agents/linux/.
PEER = 'networking/links/client.py'
SOURCE_SENT = {PEER, 'profiles/user_update.py'}
RUNNER_MODULE = 'fone_testing.platforms.linux.scenarios'


def hand_built_launches(domains, *, launches=True, skip=frozenset()):
    """``module: problem`` for every way a module under ``domains`` starts or reads a scenario file itself.

    A launch prefix (``unshare``, an outer ``--kill-after`` timeout), an interpreter, a
    scenario file's name or a path into a scenario directory, an import of a scenario path
    from the runner or of the scenario package, or a read of the scenario root: each is
    the runner's (dut.scenarios.run/start), apart from the peer's source and the control probe.
    Without ``launches`` only the scenario-file rules apply; ``skip`` names modules or
    top-level directories under ``domains`` that are not scanned.
    """
    stems = '|'.join(sorted(path.stem for path in SCENARIOS_ROOT.glob('*.py') if path.name != '__init__.py'))
    scenario_name = re.compile(rf'(?<![\w.-])(?:{stems})\.py\b|scenarios/|/scenarios$')
    interpreter = re.compile(r'\bpython3\b')
    found = []
    for path in sorted(Path(domains).rglob('*.py')):
        module = path.relative_to(domains).as_posix()
        if module in skip or module.split('/')[0] in skip:
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for value in _string_constants(path):
            if launches and (value == 'unshare' or value.startswith('--kill-after=')):
                found.append(f'{module}: launch prefix {value!r}')
            if scenario_name.search(value) and module != PEER:
                found.append(f'{module}: scenario file {value!r}')
            if launches and interpreter.search(value) and module not in SOURCE_SENT:
                found.append(f'{module}: interpreter {value!r}')
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == RUNNER_MODULE:
                allowed = {'Scenarios', *(['scenario_file'] if module == PEER else [])}
                found += [f'{module}: imports {alias.name}' for alias in node.names if alias.name not in allowed]
            elif (isinstance(node, ast.ImportFrom) and node.module == 'fone_testing.platforms.linux'
                  and any(alias.name == 'scenarios' for alias in node.names)
                  or isinstance(node, ast.Import) and any(alias.name == RUNNER_MODULE for alias in node.names)):
                found.append(f'{module}: imports the runner module')
            elif (isinstance(node, ast.Call) and _called(node) == 'scenario_file'
                  and [ast.unparse(argument) for argument in node.args] != ["'network_link'"]):
                found.append(f'{module}: reads scenario {ast.unparse(node)}')
        found += [f'{module}: imports the scenario package' for _ in scenario_imports(tree)]
        if _reads_scenarios_root(tree):
            found.append(f'{module}: reads the scenario root')
    return found


def test_domains_start_scenario_files_only_through_the_runner():
    assert hand_built_launches(PACKAGE_ROOT / 'domains') == []


# Ways around the runner a domain module could take, and the module that takes it; each must be found.
BYPASSES = {
    'interpreter': ('networking/wifi/client.py', "ARGV = ['sudo', '-n', 'python3', '-B', REMOTE + '/x.py', 'join']\n"),
    'scenario path': ('applications/mediabox.py',
                      "def deliver(ctx, data):\n    ctx.shell.upload(ctx.remote + '/scenarios/x.py', data, 'up')\n"),
    'scenario name': ('networking/wifi/client.py', "SHOWN = ['wifi.py', 'join']\n"),
    'namespace prefix': ('profiles/operations.py', "PREFIX = ['unshare', '--mount', '--propagation', 'private']\n"),
    'outer timeout': ('applications/operations.py',
                      "def bound(after, budget):\n    return ['timeout', f'--kill-after={after}', str(budget)]\n"),
    'runner import': ('networking/wifi/client.py', 'from fone_testing.platforms.linux.scenarios import closure\n'),
    'runner module': ('networking/wifi/client.py', 'from fone_testing.platforms.linux import scenarios\n'),
    'scenario root': ('profiles/operations.py', 'from fone_testing.runtime.paths import SCENARIOS_ROOT\n'),
    'package join': ('profiles/operations.py',
                     "def source(root):\n    return (root / 'scenarios' / 'x').read_text()\n"),
    'package joinpath': ('profiles/operations.py',
                         "def source(root):\n    return root.joinpath('scenarios', 'x').read_text()\n"),
    'scenario package': ('applications/mediabox.py',
                         "from importlib.resources import files\nSOURCE = files('fone_testing.scenarios')\n"),
    # The peer may read only its own scenario.
    'peer reads another': (PEER, "OTHER = scenario_file('wifi').read_text()\n"),
}


@pytest.mark.parametrize('bypass', sorted(BYPASSES))
def test_the_runner_rule_finds_each_hand_built_launch(tmp_path, bypass):
    domains = tmp_path / 'domains'
    shutil.copytree(PACKAGE_ROOT / 'domains', domains)
    assert hand_built_launches(domains) == []
    module, source = BYPASSES[bypass]
    with (domains / module).open('a') as stream:
        stream.write('\n\n' + source)
    found = hand_built_launches(domains)
    assert found and all(problem.startswith(module + ': ') for problem in found)


# Outside domains/ a launch prefix or an interpreter has other owners (the workload launcher,
# the transport's report), so only the scenario-file rules apply there. Not scanned: domains/
# (the rule above), the scenario files themselves, the runner and the path constant it reads.
OUTSIDE_DOMAINS_SKIP = frozenset({'domains', 'scenarios', 'platforms/linux/scenarios.py', 'runtime/paths.py'})


def test_no_module_outside_domains_names_or_reads_a_scenario_file():
    assert hand_built_launches(PACKAGE_ROOT, launches=False, skip=OUTSIDE_DOMAINS_SKIP) == []


OUTSIDE_BYPASSES = {
    'runner import': ('execution/qualification.py', 'from fone_testing.platforms.linux.scenarios import closure\n'),
    'scenario root': ('platforms/linux/workloads.py', 'from fone_testing.runtime.paths import SCENARIOS_ROOT\n'),
    'package joinpath': ('infrastructure/transports/commands.py',
                         "def source(root):\n    return root.joinpath('scenarios', 'x').read_text()\n"),
    'scenario name': ('platforms/linux/client.py', "SHOWN = ['wifi.py', 'join']\n"),
}


@pytest.mark.parametrize('bypass', sorted(OUTSIDE_BYPASSES))
def test_the_outside_rule_finds_each_scenario_read(tmp_path, bypass):
    package = tmp_path / 'fone_testing'
    shutil.copytree(PACKAGE_ROOT, package, ignore=shutil.ignore_patterns('__pycache__'))
    assert hand_built_launches(package, launches=False, skip=OUTSIDE_DOMAINS_SKIP) == []
    module, source = OUTSIDE_BYPASSES[bypass]
    with (package / module).open('a') as stream:
        stream.write('\n\n' + source)
    found = hand_built_launches(package, launches=False, skip=OUTSIDE_DOMAINS_SKIP)
    assert found and all(problem.startswith(module + ': ') for problem in found)


# Loader APIs that run a file by its path, and what names a scenario file's path in tests.
LOADER_CALLS = frozenset({'spec_from_file_location', 'SourceFileLoader', 'SourcelessFileLoader', 'spec_from_loader',
                          'run_path'})
SCENARIO_PATHS = frozenset({'SCENARIOS_ROOT', 'scenario_file', 'closure', 'device_file', 'device_closure'})


def _called(node):
    function = node.func
    return function.id if isinstance(function, ast.Name) else getattr(function, 'attr', None)


def scenario_imports(tree):
    """Line numbers where a module imports the scenario package or loads a file whose path names scenarios/."""
    package = 'fone_testing.scenarios'
    # A module that loads a file by its path may build that path anywhere in it.
    names_a_scenario_path = (
        bool(SCENARIO_PATHS & {part.id if isinstance(part, ast.Name) else part.attr for part in ast.walk(tree)
                               if isinstance(part, (ast.Name, ast.Attribute))})
        or any(isinstance(part, ast.Constant) and isinstance(part.value, str)
               and ('scenarios/' in part.value or part.value == 'scenarios') for part in ast.walk(tree)))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            hit = any(alias.name == package or alias.name.startswith(package + '.') for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ''
            hit = (module == package or module.startswith(package + '.')
                   or module == 'fone_testing' and any(alias.name == 'scenarios' for alias in node.names))
        elif isinstance(node, ast.Call) and _called(node) in LOADER_CALLS:
            hit = names_a_scenario_path
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            # importlib.import_module('fone_testing.scenarios.x'), mock.patch('fone_testing.scenarios.x.y').
            text = node.args[0].value
            hit = isinstance(text, str) and (text == package or text.startswith(package + '.'))
        else:
            hit = False
        if hit:
            found.append(node.lineno)
    return found


def test_tests_load_scenario_files_only_through_the_dut_import_path():
    # On the DUT a scenario is a top-level module of its directory; tests import it the same
    # way through fakes/scenario_loader.py, so there is one module object per scenario.
    loader = PROJECT_ROOT / 'tests/framework/fakes/scenario_loader.py'
    assert scenario_imports(ast.parse(loader.read_text(encoding='utf-8')))  # the rule sees the loader's own load
    found = [f'{path.relative_to(PROJECT_ROOT)}:{line}' for path in sorted((PROJECT_ROOT / 'tests').rglob('*.py'))
             if path != loader for line in scenario_imports(ast.parse(path.read_text(encoding='utf-8')))]
    assert not found, 'Scenario files loaded outside the DUT import path: ' + ', '.join(found)


# Device code runs on the DUT as copied files (agents/, scenarios/); a host module never imports it.
DEVICE_PACKAGES = ('fone_testing.agents', 'fone_testing.scenarios')


def _names_device_code(name):
    return any(name == package or name.startswith(package + '.') for package in DEVICE_PACKAGES)


def device_imports(tree, package):
    """Line numbers where a module imports device code: an import statement, or a call naming it by its dotted name.

    ``package`` is the module's dotted package: a relative import names device code once resolved against it.
    """
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            hit = any(_names_device_code(alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            # In fone_testing.execution, `from ..scenarios import health` imports fone_testing.scenarios.
            module = importlib.util.resolve_name('.' * node.level + (node.module or ''), package)
            hit = _names_device_code(module) or any(_names_device_code(module + '.' + alias.name)
                                                    for alias in node.names)
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            # importlib.import_module('fone_testing.agents.linux.x'), mock.patch('fone_testing.scenarios.x.y').
            text = node.args[0].value
            anchor = node.args[1] if len(node.args) > 1 else None
            if (isinstance(text, str) and text.startswith('.') and isinstance(anchor, ast.Constant)
                    and isinstance(anchor.value, str)):
                # importlib.import_module('.health', 'fone_testing.scenarios').
                text = importlib.util.resolve_name(text, anchor.value)
            hit = isinstance(text, str) and _names_device_code(text)
        else:
            hit = False
        if hit:
            found.append(node.lineno)
    return found


def host_device_imports(package):
    """``{module: lines}`` of every module of ``package`` outside agents/ and scenarios/ that imports device code."""
    found = {}
    for path in sorted(Path(package).rglob('*.py')):
        module = path.relative_to(package)
        if module.parts[0] in ('agents', 'scenarios'):
            continue
        lines = device_imports(ast.parse(path.read_text(encoding='utf-8')), '.'.join(('fone_testing',
                                                                                     *module.parent.parts)))
        if lines:
            found[module.as_posix()] = lines
    return found


def test_host_code_imports_no_device_code():
    # The host sends device code as files and reads only its replies (STAGE-03).
    assert host_device_imports(PACKAGE_ROOT) == {}


# Each way a host module could import device code; appended to execution/qualification.py, each must be found.
DEVICE_IMPORT_FORMS = {
    'import': 'import fone_testing.agents.linux.inventory\n',
    'from agents': 'from fone_testing.agents.linux import inventory\n',
    'from package root': 'from fone_testing import scenarios\n',
    'from scenarios': 'from fone_testing.scenarios import health\n',
    'import_module': "importlib.import_module('fone_testing.agents.linux.inventory')\n",
    'patch string': "mock.patch('fone_testing.scenarios.storage.SYS')\n",
    # The package's host code already imports relatively (domains/compute/operations.py).
    'relative': 'from ..scenarios import health\n',
    'relative package root': 'from .. import scenarios\n',
    'relative import_module': "importlib.import_module('.health', 'fone_testing.scenarios')\n",
}


@pytest.mark.parametrize('form', sorted(DEVICE_IMPORT_FORMS))
def test_the_device_import_rule_finds_each_form(tmp_path, form):
    package = tmp_path / 'fone_testing'
    shutil.copytree(PACKAGE_ROOT, package, ignore=shutil.ignore_patterns('__pycache__'))
    assert host_device_imports(package) == {}
    module = package / 'execution/qualification.py'
    source = module.read_text(encoding='utf-8')
    module.write_text(source + '\n\n' + DEVICE_IMPORT_FORMS[form], encoding='utf-8')
    # Found once, at the appended line, and nowhere else.
    assert host_device_imports(package) == {'execution/qualification.py': [len(source.splitlines()) + 3]}
