"""Linux runtime identity checks."""
from fone_testing.runtime.steps import step


@step('Compare Linux build, kernel and profile with the expected runtime')
def assert_linux_identity(identity, expected, reporting):
    observed = identity.as_dict()
    reporting.attach_json('Linux identity comparison', {'expected': expected, 'observed': observed})
    for name in ('BUILD_ID', 'kernel', 'profile'):
        assert isinstance(expected.get(name), str) and expected[name], f'Missing prepared Linux identity: {name}'
        assert observed[name] == expected[name], f'{name}: expected {expected[name]!r}, observed {observed[name]!r}'
