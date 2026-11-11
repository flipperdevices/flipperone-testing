"""MCU diagnostic commands over the leased MCU console."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.artifacts import write_json
from fone_testing.infrastructure.transports.commands import safe_output


class Mcu(Component):
    def _check(self, command, parser, *args, checkpoint='before', timeout=15):
        ctx = self.context
        response = ctx.dut.lab.mcu_cli(command, 'mcu-' + checkpoint + '-' + command.replace(' ', '-'), timeout)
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
