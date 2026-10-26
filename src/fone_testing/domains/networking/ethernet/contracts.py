"""Successful complete iperf transfer expectations."""
from fone_testing.runtime.errors import Failure


def check_iperf(data, minimum_seconds=None):
    if data.get('error'):
        raise Failure(f'iperf3: {data["error"]}')
    for side in ('sum_sent', 'sum_received'):
        result = data.get('end', {}).get(side, {})
        if result.get('bytes', 0) <= 0 or result.get('bits_per_second', 0) <= 0:
            raise Failure(f'iperf3 returned no successful {side} traffic')
        if minimum_seconds is not None and result.get('seconds', 0) < minimum_seconds:
            raise Failure(f'iperf3 {side} stopped before the required measurement interval')
