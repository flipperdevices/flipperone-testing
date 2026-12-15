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


def require(items, description, *, reporting, **fields):
    """Find the inventory entry a check is about; the lookup is its own report step."""
    expected = ', '.join(f'{key}={value}' for key, value in fields.items())
    with reporting.step(f'Verify Linux registered {description}' + (f': {expected}' if expected else '')):
        found = [item for item in items if all(item.get(key) == value for key, value in fields.items())]
        reporting.attach_json(description, {'expected': fields, 'observed': found or items})
        assert found, f'{description} missing; expected {fields}; observed: {items}'
        return found[0]


def require_i2c(devices, compatible, expected_driver, *, reporting):
    nodes = [d for d in devices['i2c'] if compatible in d['compatible']]
    return require(nodes, f'I2C device {compatible}', driver=expected_driver, reporting=reporting)
