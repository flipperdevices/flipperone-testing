"""Match the running composite descriptor and serial across DUT and host."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from fone_testing.infrastructure.transports import usb
from tests.product.system.test_baseline import test_usb_identity_matches_host as check_identity


@pytest.mark.parametrize('product', ['f12e', 'f12f'])
def test_runtime_pid_is_accepted_only_with_matching_vendor_product_and_serial(product):
    devices = {'usb_gadgets': [{'vendor': '0x37c1', 'product': '0x' + product,
                                'udc': 'controller', 'serials': ['dut']}]}
    host = [{'vendor': '37c1', 'product': product, 'serial': 'dut', 'status': 'OK'}]
    check_identity(devices, host, MagicMock())


@pytest.mark.parametrize('change', [{'serial': 'another-dut'}, {'product': 'f131'},
                                   {'vendor': '1234'}, {'status': 'Error'}])
def test_host_identity_mismatch_is_not_hidden_by_relaxing_the_pid_filter(change):
    devices = {'usb_gadgets': [{'vendor': '0x37c1', 'product': '0xf12e',
                                'udc': 'controller', 'serials': ['dut']}]}
    host = [{'vendor': '37c1', 'product': 'f12e', 'serial': 'dut', 'status': 'OK'} | change]
    with pytest.raises(AssertionError):
        check_identity(devices, host, MagicMock())


def test_an_unbound_configured_gadget_is_not_a_running_usb_identity():
    devices = {'usb_gadgets': [{'vendor': '0x37c1', 'product': '0xf12e', 'udc': '', 'serials': ['dut']}]}
    with pytest.raises(AssertionError, match='no bound'):
        check_identity(devices, [], MagicMock())


def test_host_fixture_queries_only_the_bound_dut_products(monkeypatch):
    from fone_testing.pytest_plugin.fixtures.runtime import host_usb_devices
    devices = {'usb_gadgets': [{'vendor': '0x37c1', 'product': '0xf12e', 'udc': 'controller'},
                                {'vendor': '0x37c1', 'product': '0xf131', 'udc': ''}]}
    rows = [{'vendor': '37c1', 'product': 'f12e', 'serial': 'dut', 'status': 'OK'}]
    enumerate_usb = Mock(return_value=rows)
    monkeypatch.setattr(usb, 'devices', enumerate_usb)
    assert host_usb_devices.__wrapped__(devices, MagicMock()) == rows
    enumerate_usb.assert_called_once_with('37c1', 'f12e')


def test_linux_enumeration_retains_each_actual_pid_and_optional_filter(monkeypatch, tmp_path):
    for name, vendor, product in [('dut', '37c1', 'f12e'), ('probe', '37c1', 'f131'),
                                   ('other', '1234', 'f12e')]:
        node = tmp_path / name
        node.mkdir()
        for field, value in [('idVendor', vendor), ('idProduct', product), ('serial', name), ('product', name)]:
            (node / field).write_text(value)
    monkeypatch.setattr(usb, 'Path', lambda path: tmp_path)
    assert {(row['product'], row['serial']) for row in usb.devices('37c1')} == {('f12e', 'dut'), ('f131', 'probe')}
    assert [row['serial'] for row in usb.devices('37c1', 'f12e')] == ['dut']


def test_windows_enumeration_matches_only_composite_ids_and_returns_actual_pid(monkeypatch):
    monkeypatch.setattr(usb, 'os', SimpleNamespace(name='nt'))
    calls = []
    def command(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(stdout=json.dumps({'vendor': '37c1', 'product': 'f12e',
                                                  'serial': 'dut', 'status': 'OK'}))
    monkeypatch.setattr(usb, 'subprocess', SimpleNamespace(run=command))
    assert usb.devices('37c1')[0]['product'] == 'f12e'
    assert 'PID_????\\*' in calls[0][-1]
    assert 'Substring(13,4)' in calls[0][-1]
