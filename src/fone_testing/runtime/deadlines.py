"""The existing wall-clock qualification budget, independent of a profile."""
import time
from fone_testing.runtime.errors import Failure


def remaining(deadline, cap):
    available = deadline - time.time()
    if available <= 0:
        raise Failure('overall test deadline reached; restore must continue independently')
    return min(cap, available)
