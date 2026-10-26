"""Assertions over Linux device inventory shared by product tests."""

def require(items, description, reporting=None, **fields):
    found = [item for item in items if all(item.get(key) == value for key, value in fields.items())]
    if reporting is not None:
        reporting.attach_json(description, {'expected': fields, 'observed': found or items})
    assert found, f'{description} missing; expected {fields}; observed: {items}'
    return found[0]


def require_i2c(devices, compatible, expected_driver, reporting=None):
    nodes = [d for d in devices['i2c'] if compatible in d['compatible']]
    return require(nodes, compatible, driver=expected_driver, reporting=reporting)
