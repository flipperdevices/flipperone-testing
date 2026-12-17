"""Infrastructure/operation failures, distinct from product assertions."""
from contextlib import contextmanager


class Failure(RuntimeError):
    pass


class ProtocolError(Failure):
    """The device reply could not be decoded using its protocol."""


class ConnectionLost(Failure):
    """The DUT SSH transport failed; Linux checks require a live connection."""


class CommandTimeout(Failure):
    """A bounded command did not finish; its partial output is in the command log."""


def require_available(resources, *, purpose='operation'):
    """Fail before new device operations after unsafe cleanup or termination."""
    if purpose not in ('operation', 'cleanup', 'diagnostic'):
        raise ValueError('Unknown command purpose: ' + str(purpose))
    if purpose != 'operation' or getattr(resources, 'cleanup_active', False):
        return
    reason = getattr(resources, 'quarantined', None)
    if reason:
        raise Failure('DUT controller is quarantined: ' + str(reason))
    if getattr(resources, 'interrupted', False):
        raise Failure('Run was interrupted; no new DUT operations are allowed')


@contextmanager
def cleanup_access(resources):
    """An explicit owner finalizer may drain writers and restore a blocked DUT."""
    previous = getattr(resources, 'cleanup_active', False)
    resources.cleanup_active = True
    try:
        yield
    finally:
        resources.cleanup_active = previous


class McuCrashed(AssertionError):
    """A product fault, never eligible for a transport retry."""
    def __init__(self, dut, fault, output=None):
        self.output = output
        identity = fault.get('event_id') or fault['at']
        super().__init__(f'MCU crash on {dut} ({identity})')
