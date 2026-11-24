"""The host's memtester verdict: only a complete, unmasked 16M pass is accepted.

memtester exits 0 on a masked or short run, so this parser, not the exit code, decides
the memory stage. Ported from the device runner's former validate_memtester_result.
"""
import pytest

from fone_testing.domains.compute.parsers import MEMTESTER_CHECKS, memtester
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.workload_agent import MEMTESTER_OUTPUT


EXPECTED_BYTES = 16 * 1024 * 1024


def test_complete_unmasked_pass_is_accepted():
    result = memtester(MEMTESTER_OUTPUT, EXPECTED_BYTES)
    assert result['allocated_bytes'] == 16777216
    assert result['iterations'] == 1
    assert len(result['checks']) == 18
    assert sorted(result['checks']) == sorted(MEMTESTER_CHECKS)


# Each case names the rule it breaks, so a case refused for another reason does not pass.
@pytest.mark.parametrize('text, reason', [
    (MEMTESTER_OUTPUT.replace('Done.', ''), 'full pass'),
    (MEMTESTER_OUTPUT.replace('Loop 1/1:', 'Loop 1/2:'), 'full pass'),
    (MEMTESTER_OUTPUT.replace('  Random Value        : ok\n', ''), 'integrity checks'),
    (MEMTESTER_OUTPUT.replace('  Random Value        : ok', '  Random Value        : FAILURE'), 'integrity checks'),
    (MEMTESTER_OUTPUT.replace('16777216 bytes', '8388608 bytes'), 'allocate'),
    (None, 'not returned'),
    ('', 'allocate'),
], ids=['no-done', 'loop-of-two', 'check-missing', 'check-failed', 'short-allocation', 'no-output', 'empty'])
def test_incomplete_masked_or_short_pass_fails(text, reason):
    assert text != MEMTESTER_OUTPUT
    with pytest.raises(Failure, match=reason):
        memtester(text, EXPECTED_BYTES)
