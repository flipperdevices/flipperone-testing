"""Queue/preparation time must not permit an unbounded hardware qualification."""
import pytest

from fone_testing.execution.workflow_start import qualification_budget


def test_preparation_does_not_consume_the_45_minute_qualification_window():
    assert qualification_budget(1000, 1000 + 30 * 60) == 45 * 60


def test_long_queue_reduces_window_to_global_cutoff():
    assert qualification_budget(1000, 1000 + 45 * 60) == 35 * 60


@pytest.mark.parametrize("now", [1000 - 61, 1000 + 51 * 60])
def test_rejects_invalid_clock_or_insufficient_budget_before_install(now):
    with pytest.raises(ValueError):
        qualification_budget(1000, now)
