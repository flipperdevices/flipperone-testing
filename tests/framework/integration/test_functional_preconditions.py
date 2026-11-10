"""New hardware scenarios reject missing resources before smoke can acquire a DUT."""
from pathlib import Path
import subprocess
import sys
import pytest

ROOT=Path(__file__).resolve().parents[3]


@pytest.mark.parametrize('path,option',[
    ('networking/forwarding/test_lan_bridge.py','--forwarding-config'),
    ('profiles/test_catalog.py','--expected-product-profile'),
])
def test_missing_scenario_contract_is_a_collection_error_before_device_preparation(tmp_path,path,option):
    result=subprocess.run([sys.executable,'-m','pytest','tests/product/'+path,'-q',
                           '--system-output',str(tmp_path/'output')],cwd=ROOT,capture_output=True,text=True,timeout=10)
    assert result.returncode==4,result.stdout+result.stderr
    assert option in result.stderr
    assert not (tmp_path/'output'/'ready.json').exists()


def test_switch_credentials_fail_before_dut_preparation(tmp_path):
    import json, os
    key=tmp_path/'key';key.write_text('synthetic-public-test-key')
    def peer(address,management,interface):
        return {'address':address,'interface':interface,'ssh':{'address':management,'username':'qa',
                'identity':str(key),'known_hosts':str(key)}}
    value={'schema':1,'mode':'lan-bridge','dut':{'ethernet':'end1','wifi':'wlan0'},
           'wired':peer('172.30.107.10','192.0.2.10','eth1'),
           'wireless':peer('172.30.107.20','192.0.2.20','wlan0'),
           'switch':{'vlan_id':2107,'access_ports':['ether24']}}
    config=tmp_path/'topology.json';config.write_text(json.dumps(value))
    env={k:v for k,v in os.environ.items() if not k.startswith('FONE_SWITCH_')}
    result=subprocess.run([sys.executable,'-m','pytest','tests/product/networking/forwarding/test_lan_bridge.py',
        '--forwarding-config',str(config),'--system-output',str(tmp_path/'output'),'-q'],
        cwd=ROOT,env=env,capture_output=True,text=True,timeout=10)
    assert result.returncode==4,result.stdout+result.stderr
    assert 'FONE_SWITCH_' in result.stderr
    assert not (tmp_path/'output'/'ready.json').exists()
