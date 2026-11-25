"""Scenario files the host delivers and starts through platforms/linux/scenarios.py; never imported.

A scenario file never exits or returns 95, 96 or 97: they are the guards' codes (the
delivery check's 96 and 97, the bundle check's 95), and the host would read a scenario's
own 97 as a missing file, or its own 95 as a stale bundle, and run it again.

A stage file reaches ``_watchdog`` only by attribute (``import _watchdog``, then
``_watchdog.<name>``), never ``from _watchdog import``: a bound copy would not see the
watchdog's own updates of the lease flag or a patch of its constants.
"""
