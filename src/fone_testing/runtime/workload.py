"""Workload identity shared by collection, execution metadata and reports."""
import hashlib
import json
import math


def normalized_parameters(value):
    """Equivalent JSON numbers and absent optional values have one identity."""
    if isinstance(value, dict):
        return {key: normalized_parameters(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [normalized_parameters(item) for item in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


def workload_profile_id(parameters: dict) -> str:
    parameters = normalized_parameters(parameters)
    seconds = parameters.get('cpu', {}).get('seconds')
    measured = isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and math.isfinite(seconds)
    prefix = 'cpu' + str(int(seconds)) if measured else 'unknown'
    body = json.dumps(parameters, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return prefix + '-' + hashlib.sha256(body.encode()).hexdigest()[:12]
