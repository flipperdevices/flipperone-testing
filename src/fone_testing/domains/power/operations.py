"""power operations on the prepared MCU."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step
from . import parsers


class Power(Component):
    @step('Read MCU power and battery status')
    def status(self, checkpoint='before'):
        return self.context.dut.mcu._check('power info', parsers.power, checkpoint=checkpoint)

    def readings(self, checkpoint='before'):
        """The number of every reported reading, None where the device reported none."""
        value = self.status(checkpoint=checkpoint)
        return {name: parsers.measured(value, name) for name in parsers.READINGS}
