"""Infrastructure/operation failures, distinct from product assertions."""


class Failure(RuntimeError):
    pass


class ConnectionLost(Failure):
    """The DUT SSH transport failed; Linux checks require a live connection."""


class LoadMonitoringFailed(Failure):
    """Boot/thermal monitoring no longer permits additional workloads."""


class RemovableStorageUnavailable(Failure):
    """Automatic discovery found no SD card attached to the DUT."""


class CommandTimeout(Failure):
    """A bounded command did not finish; its partial output is in the command log."""


class NotLaunched(Failure):
    """A scenario call whose delivery check refused before it started anything on the DUT."""


def require_available(context):
    """Fail before new device operations after unsafe cleanup or termination."""
    reason = getattr(context, 'quarantined', None)
    if reason:
        raise Failure('DUT controller is quarantined: ' + str(reason))
    if (getattr(context, 'user_update_interrupted', False)
            and not getattr(context, 'user_update_cleanup_active', False)):
        raise Failure('User-update run was interrupted; no new DUT operations are allowed')
