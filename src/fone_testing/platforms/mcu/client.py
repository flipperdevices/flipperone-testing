"""Typed MCU console operations. Expected product values belong to tests."""
from fone_testing.infrastructure.lab.client import Lab
from fone_testing.infrastructure.transports.commands import safe_output
from fone_testing.runtime.resources import DeviceResources
from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.errors import ProtocolError, require_available
from fone_testing.runtime.steps import step
from fone_testing.platforms.mcu import boot_response as boot_response
from fone_testing.platforms.mcu import compute_response as compute_response
from fone_testing.platforms.mcu import firmware_response as firmware_response
from fone_testing.platforms.mcu import power_response as power_response


class Mcu:
    def __init__(self, console: Lab, resources: DeviceResources):
        self.console = console
        self.resources = resources

    @property
    def reporting(self):
        return self.resources.reporting

    def command(self, command: str, *, checkpoint: str = 'before', timeout: int = 15, purpose: str = 'operation') -> str:
        require_available(self.resources, purpose=purpose)
        label = 'mcu-' + checkpoint + '-' + command.replace(' ', '-')
        options = {} if purpose == 'operation' else {'purpose': purpose}
        reply = self.console.mcu_cli(command, label, timeout, **options)
        text = safe_output(reply.stdout, self.resources.secrets).decode(errors='replace')
        if self.reporting is not None:
            self.reporting.attach_text('MCU ' + command + ' response', text)
        return text

    def _read(self, command, decode, *args, checkpoint='before', timeout=15):
        text = self.command(command, checkpoint=checkpoint, timeout=timeout)
        try:
            value = decode(text, *args)
        except ValueError as error:
            raise ProtocolError('MCU ' + command + ': ' + str(error)) from error
        if self.reporting is not None:
            self.reporting.attach_json('MCU ' + command + ' result', value)
        write_json(self.resources.output / ('mcu-' + checkpoint + '-' + command.replace(' ', '-') + '.json'), value)
        return value

    @step('Read MCU uptime')
    def uptime(self, checkpoint: str = 'before') -> int:
        return self._read('uptime', boot_response.uptime, checkpoint=checkpoint)

    @step('Read the MCU desktop application')
    def desktop(self, checkpoint: str = 'before') -> dict:
        return self._read('desktop get_run_app', boot_response.desktop, checkpoint=checkpoint)

    @step('Read MCU heap accounting')
    def heap(self, checkpoint: str = 'before') -> dict:
        return self._read('free', compute_response.heap, checkpoint=checkpoint)

    @step('Read MCU thread stacks')
    def threads(self, checkpoint: str = 'before') -> dict:
        return self._read('top 0', compute_response.threads, checkpoint=checkpoint, timeout=30)

    @step('Read MCU power and battery status')
    def power_status(self, checkpoint: str = 'before') -> dict:
        return self._read('power info', power_response.power, checkpoint=checkpoint)

    @step('Read MCU firmware and hardware identity')
    def identity(self, checkpoint: str = 'before') -> dict:
        return self._read('device_info', firmware_response.identity, checkpoint=checkpoint)

    @step('Run the MCU embedded unit tests')
    def unit_tests(self, checkpoint: str = 'before') -> dict:
        return self._read('unit_tests', firmware_response.unit_tests, checkpoint=checkpoint, timeout=60)

    @step('Read the MCU log buffer')
    def log(self, checkpoint: str = 'before') -> dict:
        return self._read('dmesg', firmware_response.log, checkpoint=checkpoint, timeout=30)

    @step('Scan the MCU {bus} I2C bus')
    def i2c_devices(self, bus: str, checkpoint: str = 'before') -> list[str]:
        return self._read('i2c search ' + bus, firmware_response.i2c_devices, bus, checkpoint=checkpoint, timeout=30)

    @step('List the MCU applications')
    def apps(self, checkpoint: str = 'before') -> dict:
        return self._read('desktop list_apps', firmware_response.apps, checkpoint=checkpoint)

    @step('Request MCU haptic effect {effect} for {duration_ms} ms')
    def haptic(self, effect: int, duration_ms: int, checkpoint: str = 'before') -> dict:
        return self._read(f'hmi_test haptic {effect} {duration_ms}', firmware_response.verdict, checkpoint=checkpoint)
