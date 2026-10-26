"""power operations on the prepared MCU."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step
from . import parsers


class Power(Component):
    @step('Read MCU power and battery status')
    def status(self, checkpoint='before'):
        return self.context.dut.mcu._check('power info', parsers.power, checkpoint=checkpoint)
