"""Product acceptance of iperf3 measurements."""


def check_iperf(data, minimum_seconds=59):
    assert not data.get('error'), data
    for side in ('sum_sent', 'sum_received'):
        result = data.get('end', {}).get(side, {})
        assert result.get('bytes', 0) > 0 and result.get('bits_per_second', 0) > 0, data
        if minimum_seconds is not None:
            assert result.get('seconds', 0) >= minimum_seconds, 'Incomplete measurement interval: ' + str(data)
