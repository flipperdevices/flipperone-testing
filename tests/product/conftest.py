"""Product-specific board applicability."""
import pytest

from tests.product import board_expectations as board


@pytest.fixture
def engineering_board(devices, reporting):
    with reporting.step('Verify the DUT is the engineering board these expectations describe'):
        observed = devices.get('model')
        # Every product check runs this; a matching board needs no file of its own.
        if observed != board.MODEL:
            reporting.attach_json('Board contract', {'expected': board.MODEL, 'observed': observed})
        assert observed == board.MODEL, f'Expected {board.MODEL}; observed board: {observed!r}'
