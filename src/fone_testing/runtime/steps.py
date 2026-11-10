"""Semantic operations inside a test, using the sanitized reporting facade."""
from functools import wraps
from inspect import signature
from string import Formatter


def placeholders(title):
    """Names of the parameters a step title asks to show, such as ``{bus}``."""
    names = []
    for _, name, spec, conversion in Formatter().parse(title):
        if name is None:
            continue
        if not name.isidentifier() or spec or conversion:
            raise ValueError('A step title placeholder must be a plain parameter name: ' + title)
        names.append(name)
    return names


def render(title, names, values):
    shown = {}
    for name in names:
        value = values[name]
        # An object's text form may expose a credential it carries.
        if not isinstance(value, (str, int, float)):
            raise TypeError(f'Step title placeholder {name!r} accepts text or a number only')
        shown[name] = value
    return title.format(**shown)


def step(title):
    """Use the existing reporting facade without capturing arguments or secrets.

    Components expose ``reporting``; assertion helpers accept it explicitly.
    A title may name text or numeric parameters it needs, for example
    ``'Scan the MCU {bus} I2C bus'``; nothing else about the call is recorded.
    wraps preserves pytest signatures and native Allure/history identities.
    """
    names = placeholders(title)

    def decorate(function):
        parameters = signature(function)
        unknown = [name for name in names if name not in parameters.parameters]
        if unknown:
            raise ValueError(f'{function.__qualname__} has no parameter for step title placeholder {unknown[0]!r}')

        @wraps(function)
        def execute(*args, **kwargs):
            bound = parameters.bind(*args, **kwargs)
            bound.apply_defaults()
            values = bound.arguments
            text = render(title, names, values) if names else title
            reporter = values.get('reporting')
            if reporter is None:
                reporter = getattr(values.get('self'), 'reporting', None)
            if reporter is None:
                return function(*args, **kwargs)
            with reporter.step(text):
                return function(*args, **kwargs)
        return execute
    return decorate
