"""Runtime identity expectations."""
from fone_testing.runtime.errors import Failure


def require_identity(expected, actual):
    for key in ('BUILD_ID', 'kernel', 'profile'):
        if actual.get(key) != expected[key]:
            raise Failure(f'{key}: expected {expected[key]!r}, observed {actual.get(key)!r}')
