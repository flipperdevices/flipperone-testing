"""Explicit resource absences that qualification may report without failing."""
import pytest


class MissingRemovableMedia(pytest.skip.Exception):
    """The SD integrity case cannot run because the DUT has no SD card."""
