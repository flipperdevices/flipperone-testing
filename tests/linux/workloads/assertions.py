"""Acceptance of results from bounded workload tools."""
from fone_testing.runtime.steps import step


def require_baseline(baseline, reporting):
    with reporting.step('Require the workload preparation recorded earlier in this run'):
        assert baseline is not None, 'No workload baseline was recorded; run workload preparation first'


@step('Verify the workload completed successfully with its observations intact')
def completed(result, reporting):
    assert result.get('exit_code') == 0, result
    assert result.get('status') == 'pass', result
    assert not result.get('telemetry', {}).get('error'), result
