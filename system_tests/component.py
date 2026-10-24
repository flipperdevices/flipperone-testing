"""Components share execution context, never ownership of a second lab lease."""
from contextlib import nullcontext


class Component:
    def __init__(self, context):
        self.context = context

    @property
    def reporting(self):
        return self.context.reporting

    def step(self, title):
        return self.reporting.step(title) if self.reporting is not None else nullcontext()

    def attach(self, title, value):
        if self.reporting is not None:
            self.reporting.attach_json(title, value)
