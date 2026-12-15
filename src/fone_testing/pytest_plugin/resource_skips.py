"""Explicit resource absences that qualification may report without failing."""
import pytest


class UnavailableResource(pytest.skip.Exception):
    """A resource the selected plan may explicitly allow to be absent."""
    def __init__(self, resource: str, reason: str):
        super().__init__(reason)
        self.resource = resource
