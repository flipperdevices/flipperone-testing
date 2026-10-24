"""Semantic steps shared by component methods and ordinary pytest checks."""
from contextlib import nullcontext
from functools import wraps
from inspect import signature


def step(title):
    """Use the existing reporting facade without capturing arguments or secrets.

    Components expose ``reporting``; tests explicitly request that fixture.
    wraps preserves pytest signatures and native Allure/history identities.
    """
    def decorate(function):
        parameters = signature(function)

        @wraps(function)
        def execute(*args, **kwargs):
            values = parameters.bind(*args, **kwargs).arguments
            reporter = values.get('reporting')
            if reporter is None:
                reporter = getattr(values.get('self'), 'reporting', None)
            with reporter.step(title) if reporter is not None else nullcontext():
                return function(*args, **kwargs)
        return execute
    return decorate
