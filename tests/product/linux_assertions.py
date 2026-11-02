"""Assertions over Linux device inventory shared by product tests."""
from math import isfinite


def require_number(device, field, *, integer=False):
    raw = device.get(field)
    message = f'{device.get("name", "Device")} missing or invalid {field} reading: {raw!r}'
    assert raw is not None, message
    try:
        value = int(raw) if integer else float(raw)
    except (TypeError, ValueError):
        raise AssertionError(message) from None
    assert integer or isfinite(value), message
    return value


def require(items, description, reporting=None, **fields):
    found = [item for item in items if all(item.get(key) == value for key, value in fields.items())]
    if reporting is not None:
        reporting.attach_json(description, {'expected': fields, 'observed': found or items})
    assert found, f'{description} missing; expected {fields}; observed: {items}'
    return found[0]


def require_i2c(devices, compatible, expected_driver, reporting=None):
    nodes = [d for d in devices['i2c'] if compatible in d['compatible']]
    return require(nodes, compatible, driver=expected_driver, reporting=reporting)
