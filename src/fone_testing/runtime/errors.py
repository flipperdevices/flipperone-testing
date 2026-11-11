"""Infrastructure/operation failures, distinct from product assertions."""


class Failure(RuntimeError):
    pass


class ConnectionLost(Failure):
    """The DUT SSH transport failed; Linux checks require a live connection."""


class LoadMonitoringFailed(Failure):
    """Boot/thermal monitoring no longer permits additional workloads."""


class CommandTimeout(Failure):
    """A bounded command did not finish; its partial output is in the command log."""
