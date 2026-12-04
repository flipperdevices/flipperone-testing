"""Collect Linux smoke and explicit pytest selectors without a DUT."""
from pathlib import Path

import pytest


pytest_plugins = ('pytester',)


@pytest.fixture
def smoke_collection(pytester):
    source = Path(__file__).resolve().parents[3] / 'src'
    pytester.makeini(f'[pytest]\npythonpath = {source}\nmarkers = linux_smoke')
    pytester.makeconftest("pytest_plugins = ('fone_testing.pytest_plugin.options',)")
    pytester.makepyfile(test_product="""
        import pytest

        @pytest.mark.linux_smoke
        def test_smoke():
            pass

        def test_other():
            pass

        class TestRouter:
            @pytest.mark.parametrize('band', ['5ghz', '2ghz'])
            def test_ap(self, band):
                pass

            def test_ap_neighbor(self):
                pass

        class TestRouterNeighbor:
            def test_ap(self):
                pass
    """)
    for directory in ('wifi', 'wifi_neighbor'):
        path = pytester.mkdir(directory)
        (path / '__init__.py').touch()
        (path / 'test_station.py').write_text('def test_station():\n    pass\n')
    return pytester


ROUTER = 'test_product.py::TestRouter'
AP = f'{ROUTER}::test_ap'


@pytest.mark.parametrize(('selectors', 'expected'), [
    (('wifi', AP), {f'{AP}[2ghz]', f'{AP}[5ghz]', 'wifi/test_station.py::test_station'}),
    ((ROUTER,), {f'{AP}[2ghz]', f'{AP}[5ghz]', f'{AP}_neighbor'}),
    ((f'{AP}[5ghz]',), {f'{AP}[5ghz]'}),
])
def test_linux_smoke_includes_exact_selectors(smoke_collection, selectors, expected):
    args = [arg for selector in selectors for arg in ('--linux-smoke-with', selector)]
    result = smoke_collection.runpytest_subprocess('--collect-only', '-q', *args)
    assert result.ret == pytest.ExitCode.OK
    nodes = [line for line in result.stdout.lines if '::' in line]
    assert sorted(nodes) == sorted({'test_product.py::test_smoke', *expected})


def test_linux_smoke_rejects_unmatched_selector(smoke_collection):
    result = smoke_collection.runpytest_subprocess('--collect-only', '-q', '--linux-smoke-with', 'wif')
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(['*Linux smoke selectors matched no tests: wif*'])
