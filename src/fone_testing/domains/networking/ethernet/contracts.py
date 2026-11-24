"""Successful complete iperf transfer expectations."""
import json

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


def check_server(reply):
    """The DUT server's own iperf3 JSON, returned in its launcher reply, judged on the host.

    iperf3 can report an error in its JSON and still exit 0, so the exit code alone
    does not pass the server.
    """
    if reply.get('truncated'):
        raise Failure('iperf3 server reply exceeded the size cap; the transfer cannot be judged')
    output = reply.get('output')
    try:
        data = json.loads(output.get('network-server.log') if isinstance(output, dict) else None)
    except (TypeError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise Failure('iperf3 server did not produce valid JSON')
    if data.get('error'):
        raise Failure(f'iperf3 server error: {data["error"]}')
    if not data.get('end'):
        raise Failure('iperf3 server did not report a completed transfer')
    return data
