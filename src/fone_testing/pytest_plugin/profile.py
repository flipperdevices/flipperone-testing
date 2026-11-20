"""Apply an explicit profile with native pytest parametrization."""
from pathlib import Path
import pytest

from fone_testing.execution.profiles import PROFILE_COUNTS, expected_profile_counts
from fone_testing.runtime.paths import PROJECT_ROOT


def pytest_addoption(parser):
    parser.getgroup('execution-profile').addoption(
        '--fone-profile', choices=tuple(PROFILE_COUNTS),
        help='Select the complete qualification profile using the checkout root as the collection anchor')


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    selections = getattr(config, '_fone_profile', None)
    if not selections:
        return
    anchors = config.getoption('file_or_dir')
    if any((PROJECT_ROOT / anchor).resolve() != PROJECT_ROOT for anchor in anchors):
        raise pytest.UsageError('--fone-profile selects test paths; use the checkout root as the collection anchor')
    if config.getoption('--dut-host'):
        raise pytest.UsageError('Qualification uses fo-lab; direct DUT access is baseline-only')
    phases = tuple(expected_profile_counts(config.getoption('--fone-profile')))
    paths = []
    previous = -1
    for selection in selections:
        if selection.phase not in phases:
            raise pytest.UsageError('Unknown profile phase: ' + selection.phase)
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
        if selection.requires:
            marks.append(pytest.mark.nightly_requires(*selection.requires))
        if selection.provides:
            marks.append(pytest.mark.nightly_provides(*selection.provides))
        choices.append(pytest.param(index, marks=marks, id=selection.checkpoint or selection.phase))
    if choices:
        metafunc.parametrize('_fone_profile_case', choices, indirect=True)


@pytest.fixture(autouse=True)
def _fone_profile_case(request):
    return getattr(request, 'param', None)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    selections = getattr(config, '_fone_profile', None)
    if not selections:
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
