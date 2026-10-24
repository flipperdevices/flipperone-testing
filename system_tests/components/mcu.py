"""Semantic MCU operations over the leased fo-lab CLI."""

from reporting.steps import step
from system_tests.component import Component
from system_tests.artifacts import write_json
from system_tests.transport import safe_output
from nightly import mcu

class Mcu(Component):
    def _check(self, command, parser, *args, checkpoint='before', timeout=15):
        ctx = self.context
        response = ctx.commands.run(['fo', 'uart', 'dut0', 'mcu-cli', command, '--timeout', str(timeout)],
                                'mcu-' + checkpoint + '-' + command.replace(' ', '-'),
                                timeout=timeout + 10)
        text = safe_output(response.stdout, ctx.secrets).decode(errors='replace')
        if ctx.reporting is not None:
            ctx.reporting.attach_text('MCU ' + command + ' response', text)
        try:
            value = parser(text, *args)
        except ValueError as error:
            raise AssertionError('MCU ' + command + ': ' + str(error)) from None
        if ctx.reporting is not None:
            ctx.reporting.attach_json('MCU ' + command + ' result', value)
        write_json(ctx.output / ('mcu-' + checkpoint + '-' + command.replace(' ', '-') + '.json'), value)
        return value

    @step('Verify MCU firmware and hardware identity')
    def identity(self, checkpoint='before'):
        ctx = self.context
        from nightly.mcu import identity
        uid = ctx.initial['report']['versions']['mcu']['rp2350_hardware_uid']
        return self._check('device_info', identity, ctx.candidate['mcu']['expect'], uid,
                              checkpoint=checkpoint)

    @step('Read MCU heap accounting')
    def heap(self, checkpoint='before'):
        return self._check('free', mcu.heap, checkpoint=checkpoint)

    @step('Read MCU power and battery status')
    def power(self, checkpoint='before'):
        return self._check('power info', mcu.power, checkpoint=checkpoint)

    @step('Read the MCU desktop application')
    def desktop(self, checkpoint='before'):
        return self._check('desktop get_run_app', getattr(self.context, 'desktop_parser', mcu.desktop), checkpoint=checkpoint)

    @step('Read MCU uptime')
    def uptime(self, checkpoint='before'):
        return self._check('uptime', mcu.uptime, checkpoint=checkpoint)

    @step('Run the MCU embedded unit tests')
    def unit_tests(self, checkpoint='before'):
        return self._check('unit_tests', mcu.unit_tests, checkpoint=checkpoint, timeout=60)
