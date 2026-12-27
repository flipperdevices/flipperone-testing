"""The ASoC headset needs both the MCU driver and the jack evdev node."""
import pytest

from tests.linux import board_expectations as board
from tests.linux.controls import test_initialization as controls


CELL = dict(name='flipper-one-headset', driver='flipper-one-headset')
JACK = dict(name='Flipper One NAU8822 flipper-one-headset-jack', driver=None, events=['event6'])


def check_headset(cells, inputs, reporting):
    devices = dict(mcu_functions=cells, input=inputs)
    headset = next(pair for pair in board.INPUT_DEVICES if pair[0] == JACK['name'])
    controls.TestControlsInitialization().test_input_device_initialized(
        devices, *headset, reporting)


def test_headset_registration(reporting):
    check_headset([CELL], [JACK], reporting)


@pytest.mark.parametrize('cells,inputs', [
    ([], [JACK]),
    ([dict(CELL, driver=None)], [JACK]),
    ([dict(CELL, driver='flipper-one-input')], [JACK]),
    ([CELL], [dict(name='Flipper One Headset', driver='flipper-one-input', events=['event3'])]),
    ([CELL], [dict(JACK, name='DP0 HDMI/DP,pcm=0')]),
    ([CELL], [dict(JACK, events=[])]),
])
def test_incomplete_headset_registration_fails(cells, inputs, reporting):
    with pytest.raises(AssertionError, match='missing|No evdev'):
        check_headset(cells, inputs, reporting)
