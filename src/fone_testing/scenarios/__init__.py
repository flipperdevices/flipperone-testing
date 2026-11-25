"""Scenario files the host delivers and starts through platforms/linux/scenarios.py; never imported.

A scenario file never exits or returns 96 or 97: they are the delivery check's codes, and
the host would read a scenario's own 97 as a missing file and run it again.
"""
