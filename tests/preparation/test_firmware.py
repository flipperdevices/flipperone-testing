"""Actual managed writes must produce a verified runtime, not just a zero exit."""
import json
import os
from pathlib import Path


def test_requested_image_was_written_and_runtime_verified():
    component = os.environ['FO_COMPONENT']
    response = json.loads(Path('prepared.json').read_text())
    desired = json.loads(Path(f'firmware/baseline-{component}.json').read_text())
    assert response['ok'] is True
    report = response['report']
    assert report['ok'] is True and report['state'] == 'linux'
    assert report['manifest'] == desired
    flashed = [s for s in report['steps'] if s['name'].startswith('flash-')]
    assert len(flashed) == 1 and flashed[0]['name'] == f'flash-{component}'
    assert flashed[0]['result']['verified'] is True
    assert flashed[0]['result']['sha256'] == desired[component]['sha256']
    assert report['versions']['mcu']['rp2350_firmware_commit'] == '93d73772'
    assert report['versions']['mcu']['rp2350_firmware_commit_dirty'] == 'false'
    assert report['versions']['linux']['BUILD_ID'] == '1178'
    assert report['versions']['linux']['profile'] == 'Desktop'
    assert report['versions']['linux']['kernel'] == '7.3.0-rc2-g28eede17bed1'
    assert json.loads(Path(os.environ['FO_LEASE']).read_text()) == response['lease']
