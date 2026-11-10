"""The one JSON loader for evidence: ambiguous or non-finite input is an error."""
from __future__ import annotations

import json
import math


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def _reject_constant(_name):
    raise ValueError('Non-finite JSON number')


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('Non-finite JSON number')
    return value


def loads(data):
    """Parse text or bytes; raise ValueError for duplicate keys, NaN, Infinity or overflow.

    The error never repeats the parser's message or the malformed source, so a
    caller may report it next to published evidence.
    """
    try:
        return json.loads(data, object_pairs_hook=_unique_object, parse_constant=_reject_constant,
                          parse_float=_finite_float)
    except (ValueError, RecursionError):
        raise ValueError('Invalid JSON') from None
