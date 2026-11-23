"""Product-specific board applicability and optional diagnostic evidence."""
import pytest

from fone_testing.runtime.errors import Failure
from tests.product import board_expectations as board


@pytest.fixture
def engineering_board(devices, reporting):
    with reporting.step('Verify the DUT is the engineering board these expectations describe'):
        observed = devices.get('model')
        # Every product check runs this; a matching board needs no file of its own.
        if observed != board.MODEL:
            reporting.attach_json('Board contract', {'expected': board.MODEL, 'observed': observed})
        assert observed == board.MODEL, f'Expected {board.MODEL}; observed board: {observed!r}'


@pytest.fixture
def mcu_log_evidence(suite, dut, checkpoint, reporting):
    """Read the log once per checkpoint without turning diagnostics into a health verdict."""
    if not hasattr(suite, '_mcu_log_checkpoints'):
        suite._mcu_log_checkpoints = set()
    if checkpoint not in suite._mcu_log_checkpoints:
        suite._mcu_log_checkpoints.add(checkpoint)
        try:
            dut.firmware.log(checkpoint=checkpoint)
        except (AssertionError, Failure) as error:
            reporting.attach_text('MCU log unavailable at ' + checkpoint, str(error))
