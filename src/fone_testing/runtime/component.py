"""Common command-evidence access over explicitly typed connection resources."""
from contextlib import nullcontext
from fone_testing.runtime.resources import DeviceResources


class Component:
    def __init__(self, resources: DeviceResources):
        self.resources = resources

    @property
    def reporting(self):
        return self.resources.reporting

    def step(self, title):
        return self.reporting.step(title) if self.reporting is not None else nullcontext()

    def attach(self, title, value):
        if self.reporting is not None:
            self.reporting.attach_json(title, value)
