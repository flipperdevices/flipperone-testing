"""Acceptance tests: no xfail or skips for mandatory preparation guarantees."""
import json
import os
from pathlib import Path


def test_state_and_baseline_identity():
    suite = os.environ['FO_SUITE']
    response = json.loads(Path('ready.json').read_text())
    assert response['ok'] is True
    report = response['report']
    assert report['ok'] is True and report['state'] == os.environ['FO_STATE']
    assert report['manifest'] is None  # state-only jobs never request a flash
    mcu = report['versions']['mcu']
    assert mcu['rp2350_firmware_commit'] == '93d73772'
    assert mcu['rp2350_firmware_commit_dirty'] == 'false'
    assert mcu['rp2350_firmware_target'] == '2'
    if suite == 'linux':
        linux = report['versions']['linux']
        assert linux['BUILD_ID'] == '1178'
        assert linux['kernel'] == '7.3.0-rc2-g28eede17bed1'
        assert linux['profile'] == 'Desktop'


def test_updated_lease_is_visible_inside_container():
    response = json.loads(Path('ready.json').read_text())
    lease = json.loads(Path(os.environ['FO_LEASE']).read_text())
    assert lease == response['lease']
    dut = lease['duts'][0]
    assert dut['state'] == os.environ['FO_STATE']
    assert ('network' in dut) == (os.environ['FO_SUITE'] == 'linux')


def test_runner_granted_the_requested_resources():
    lease = json.loads(Path(os.environ['FO_LEASE']).read_text())
    assert len(lease['duts']) == int(os.environ.get('FO_DUTS', '1'))
    for index, dut in enumerate(lease['duts']):
        assert dut['name'] == f'dut{index}'
        for variable, field in (('FO_UARTS', 'uarts'), ('FO_USB', 'usb')):
            requested = set(os.environ.get(variable, '').replace(',', ' ').split())
            # An omitted/empty selector grants every available resource.
            if requested:
                assert set(dut.get(field, {})) == requested, (dut['name'], variable)
