"""Apply an explicit profile with native pytest parametrization."""
from pathlib import Path
import pytest

from fone_testing.execution.profiles import REPORT_SUITES, RUNTIMES
from fone_testing.runtime.paths import PROJECT_ROOT


def pytest_addoption(parser):
    parser.getgroup('execution-profile').addoption(
        '--fone-profile', choices=tuple(REPORT_SUITES),
        help='Select the complete qualification profile using the checkout root as the collection anchor')


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    config.addinivalue_line('markers', 'nightly_phase(name): ordered qualification completion group')
    config.addinivalue_line('markers', 'fone_runtime(name): runtime needed by this profile selection')
    config.addinivalue_line('markers', 'fone_min_remaining(seconds): required qualification time before a case')
    config.addinivalue_line('markers', 'fone_optional_resource(name): named resource this selection allows to be absent')
    config.addinivalue_line('markers', 'fone_stop_on_failure: stop the run if this required preparation fails')
    selections = getattr(config, '_fone_profile', None)
    if not selections:
        return
    anchors = config.getoption('file_or_dir')
    if any((PROJECT_ROOT / anchor).resolve() != PROJECT_ROOT for anchor in anchors):
        raise pytest.UsageError('--fone-profile selects test paths; use the checkout root as the collection anchor')
    if config.getoption('--dut-host'):
        raise pytest.UsageError('Qualification uses fo-lab; direct DUT access is baseline-only')
    phases = tuple(dict.fromkeys(selection.phase for selection in selections))
    paths = []
    previous = -1
    for selection in selections:
        if type(selection.minimum_remaining_seconds) is not int or selection.minimum_remaining_seconds < 0:
            raise pytest.UsageError('Profile minimum_remaining_seconds must be a non-negative integer')
        if selection.runtime is not None and selection.runtime not in RUNTIMES:
            raise pytest.UsageError('Unknown profile runtime: ' + str(selection.runtime))
        if (not isinstance(selection.optional_resources, tuple)
                or any(not isinstance(name, str) or not name.strip() for name in selection.optional_resources)
                or len(set(selection.optional_resources)) != len(selection.optional_resources)
                or type(selection.stop_on_failure) is not bool):
            raise pytest.UsageError('Invalid optional resources or stop_on_failure in profile selection')
        position = phases.index(selection.phase)
        if position < previous or not selection.tests:
            raise pytest.UsageError('Profile selections must follow the declared phase order')
        previous = position
        for selector in selection.tests:
            name = selector.split('::')[0]
            path = (PROJECT_ROOT / name).resolve()
            if not path.is_relative_to(PROJECT_ROOT / 'tests') or not path.is_file():
                raise pytest.UsageError('Invalid profile test path: ' + name)
            if str(path) not in paths:
                paths.append(str(path))
    config.args = [str(PROJECT_ROOT / 'tests/product')] + [
        name for name in paths if not Path(name).is_relative_to(PROJECT_ROOT / 'tests/product')]
    config._fone_profile_seen = set()


def matches(nodeid, selector):
    return nodeid == selector or nodeid.startswith(selector + '::')


def pytest_generate_tests(metafunc):
    selections = getattr(metafunc.config, '_fone_profile', None)
    if not selections:
        return
    nodeid = metafunc.definition.nodeid.replace('\\', '/')
    choices = []
    for index, selection in enumerate(selections):
        selected = [selector for selector in selection.tests if matches(nodeid, selector)]
        if not selected:
            continue
        metafunc.config._fone_profile_seen.update((index, selector) for selector in selected)
        marks = [pytest.mark.nightly_phase(selection.phase)]
        if selection.checkpoint:
            marks.append(pytest.mark.fone_checkpoint(selection.checkpoint))
        if selection.runtime:
            marks.append(pytest.mark.fone_runtime(selection.runtime))
        if selection.minimum_remaining_seconds:
            marks.append(pytest.mark.fone_min_remaining(selection.minimum_remaining_seconds))
        marks.extend(pytest.mark.fone_optional_resource(name) for name in selection.optional_resources)
        if selection.stop_on_failure:
            marks.append(pytest.mark.fone_stop_on_failure)
        choices.append(pytest.param(index, marks=marks, id=selection.checkpoint or selection.phase))
    if choices:
        metafunc.parametrize('_fone_profile_case', choices, indirect=True)


@pytest.fixture(autouse=True)
def _fone_profile_case(request):
    return getattr(request, 'param', None)


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_collection_modifyitems(config, items):
    # Resolve and save the complete profile before pytest or TestOps filters it.
    # A deselected case stays mandatory for qualification completion.
    selections = getattr(config, '_fone_profile', None)
    if not selections:
        yield
        return
    missing = [selector for index, selection in enumerate(selections) for selector in selection.tests
               if (index, selector) not in config._fone_profile_seen]
    if missing:
        raise pytest.UsageError('Profile selectors matched no tests: ' + ', '.join(missing))
    for item in items:
        if Path(item.path).is_relative_to(PROJECT_ROOT / 'tests/product'):
            base = item.nodeid.split('[')[0]
            if not any(matches(base, selector) for selector in config._fone_product_selectors):
                raise pytest.UsageError('Product test is missing from the full nightly plan: ' + item.nodeid)
    chosen, excluded = [], []
    for item in items:
        index = getattr(getattr(item, 'callspec', None), 'params', {}).get('_fone_profile_case')
        if index is None:
            excluded.append(item)
        else:
            chosen.append(item)
    if excluded:
        config.hook.pytest_deselected(items=excluded)
    def order(item):
        index = item.callspec.params['_fone_profile_case']
        base = item.nodeid.split('[')[0]
        position = next(i for i, selector in enumerate(selections[index].tests) if matches(base, selector))
        return index, position
    items[:] = sorted(chosen, key=order)
    config._fone_plan = {selection.phase: [] for selection in selections}
    for item in items:
        phase = selections[item.callspec.params['_fone_profile_case']].phase
        config._fone_plan[phase].append(item.nodeid)
    yield
