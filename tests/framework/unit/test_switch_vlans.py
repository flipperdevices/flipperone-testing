"""Client ownership, uncertain SSH outcomes, and provisioned topology constraints."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import subprocess
import pytest
from fone_testing.infrastructure.equipment.mikrotik_switch.client import SwitchVLANs, SwitchTransport, SwitchError
from fone_testing.infrastructure.equipment.mikrotik_switch.provision import render, ssh_command

INFO={'schema':1,'bridge':'bridge1','trunk':'ether2','access_ports':['ether24'], 'vlan_min':2100,'vlan_max':2199,'trunk_ports':['ether2','ether4']}


def transport(request):
    op=request['operation']
    result=INFO if op=='acquire' else {'restored':True} if op=='release' else {
        'vlan_id':request.get('vlan_id'),'access_ports':request.get('ports',[]),'tagged_ports':request.get('tagged_ports',['ether2']),'bridge':'bridge1'}
    return {'ok':True,'request':request['request'],'result':result}


def test_resources_are_released_when_the_product_assertion_fails():
    calls=[]
    def observed(request):calls.append(request);return transport(request)
    with pytest.raises(AssertionError):
        with SwitchVLANs(observed) as switch:
            vlan=switch.create(2101,'ether24')
            assert vlan.tagged_ports==('ether2',)
            raise AssertionError('product failed')
    assert [x['operation'] for x in calls]==['acquire','create','release']
    assert len({x['token'] for x in calls})==1


def test_a_lost_acquire_response_attempts_own_release_without_claiming_success():
    calls=[]
    def uncertain(request):
        calls.append(request)
        if request['operation']=='acquire':raise SwitchError('lost response')
        return transport(request)
    with pytest.raises(SwitchError,match='lost response'):
        with SwitchVLANs(uncertain):pass
    assert [x['operation'] for x in calls]==['acquire','release']
    assert calls[0]['token']==calls[1]['token']


@pytest.mark.parametrize('vid,ports',[(True,['ether24']),(200,['ether24']),(2200,['ether24']),
 (2100,[]),(2100,['ether23']),(2100,['ether24','ether24']),(2100,['ether24;reboot'])])
def test_invalid_or_management_port_requests_never_reach_the_switch(vid,ports):
    network=Mock(side_effect=transport)
    with SwitchVLANs(network) as switch:
        with pytest.raises(ValueError):switch.create(vid,*ports)
    assert [c.args[0]['operation'] for c in network.call_args_list]==['acquire','release']


def test_resources_cannot_be_removed_by_another_controller():
    with SwitchVLANs(transport) as owner, SwitchVLANs(transport) as foreign:
        vlan=owner.create(2100,'ether24')
        with pytest.raises(ValueError,match='does not belong'):foreign.remove(vlan)
        owner.remove(vlan)


def test_unconfirmed_restoration_is_not_a_pass():
    def incomplete(request):
        value=transport(request)
        if request['operation']=='release':value['result']={'restored':False}
        return value
    with pytest.raises(SwitchError,match='complete restoration'):
        with SwitchVLANs(incomplete):pass


def test_successful_ssh_exit_without_a_matching_routeros_envelope_is_not_success(monkeypatch,tmp_path):
    t=SwitchTransport('192.0.2.1','ci',tmp_path/'key',tmp_path/'hosts')
    request={'operation':'status','request':'a'*32,'token':'b'*32}
    run=Mock(return_value=SimpleNamespace(returncode=0,stdout=b'RouterOS script error\n'))
    monkeypatch.setattr(subprocess,'run',run)
    with pytest.raises(SwitchError,match='matching broker'):t(request)
    argv=run.call_args.args[0]
    assert 'StrictHostKeyChecking=yes' in argv and 'BatchMode=yes' in argv
    assert '/system script run fo-vlan-control' in argv[-1]


def test_switch_transport_accepts_only_the_matching_nonce(monkeypatch,tmp_path):
    t=SwitchTransport('192.0.2.1','ci',tmp_path/'key',tmp_path/'hosts')
    request={'operation':'status','request':'a'*32,'token':'b'*32}
    envelope={'ok':True,'request':'c'*32,'result':{}}
    monkeypatch.setattr(subprocess,'run',lambda *a,**kw: SimpleNamespace(returncode=0,stdout=('FO_VLAN '+json.dumps(envelope)).encode()))
    with pytest.raises(SwitchError):t(request)
    envelope['request']=request['request']
    assert t(request)==envelope


@pytest.mark.parametrize('change',[
 {'trunk':'ether24'}, {'access_ports':['ether2']}, {'access_ports':['ether24','ether24']},
 {'first':200,'last':201}, {'first':300,'last':310}, {'sources':['0.0.0.0/0']},
 {'bridge':'bridge1; /system reboot'}, {'access_ports':['ether24;bad']},
])
def test_renderer_rejects_unsafe_or_overlapping_topology(change):
    args={'bridge':'bridge1','trunk':'ether2','access_ports':['ether24']}
    sources=change.pop('sources',['192.0.2.1/32'])
    args.update(change)
    with pytest.raises(ValueError):render('ssh-ed25519 AAAA tests',sources,**args)


def test_rendered_broker_is_bounded_and_uses_read_only_ci_identity():
    setup=render('ssh-ed25519 AAAA tests',['192.0.2.1/32'],bridge='bridge1',trunk='ether2',access_ports=['ether24'])
    command=ssh_command(setup)
    assert len(command.encode())<=65535
    assert 'policy=ssh,read' in command
    assert 'FO_VLAN_PROVISIONED' in command
    assert '/interface bridge set' not in command and '/ip route add' not in command
    folder=Path(__file__).parents[3]/'src/fone_testing/infrastructure/equipment/mikrotik_switch/routeros'
    common=(folder/'common.rsc').read_text()
    assert 'uplink VLAN membership changed concurrently' in common
    assert common.index('/interface bridge vlan remove')<common.index('frame-types=($saved->"frames")')


def test_tagged_only_relay_vlan_keeps_the_access_port_free():
    calls=[]
    def observed(request):calls.append(request);return transport(request)
    with SwitchVLANs(observed) as switch:
        vlan=switch.create(2102,tagged_ports=('ether2','ether4'))
        assert vlan.access_ports==() and vlan.tagged_ports==('ether2','ether4')
    assert calls[1]['ports']==[] and calls[1]['tagged_ports']==['ether2','ether4']


@pytest.mark.parametrize('tags',[(),('ether4',),('ether2','ether2'),('ether2','ether1')])
def test_relay_vlan_rejects_unreserved_or_duplicate_trunks(tags):
    with SwitchVLANs(transport) as switch:
        with pytest.raises(ValueError):switch.create(2102,tagged_ports=tags)


def test_malformed_success_reply_cannot_acquire_a_lease():
    calls=[]
    def malformed(request):
        calls.append(request)
        value=transport(request)
        if request['operation']=='acquire':value['result']=[False,{}]
        return value
    with pytest.raises(SwitchError,match='malformed result'):
        with SwitchVLANs(malformed):pass
    assert [x['operation'] for x in calls]==['acquire','release']


def test_routeros_result_keys_with_underscores_are_quoted():
    import re
    folder=Path(__file__).parents[3]/'src/fone_testing/infrastructure/equipment/mikrotik_switch/routeros'
    for path in folder.glob('*.rsc'):
        assert not re.search(r'[;{]\s*[A-Za-z][A-Za-z_]*_[A-Za-z_]*=',path.read_text()),path


@pytest.mark.parametrize('value',[
    {'vlan_id':2101,'access_ports':['ether24'],'command':'reboot'},
    {'vlan_id':True,'access_ports':['ether24']},
    {'vlan_id':2101,'access_ports':['ether24','ether24']},
    {'vlan_id':2101,'access_ports':['ether24;bad']},
    {'vlan_id':2101,'access_ports':[]},
    {'vlan_id':2101,'access_ports':['ether24'],'tagged_ports':['ether24']},
])
def test_forwarding_resource_contract_rejects_unsafe_static_switch_config(value):
    from fone_testing.infrastructure.equipment.mikrotik_switch.client import vlan_configuration
    with pytest.raises(ValueError):vlan_configuration(value)


def test_forwarding_resource_contract_accepts_access_and_relay_paths():
    from fone_testing.infrastructure.equipment.mikrotik_switch.client import vlan_configuration
    assert vlan_configuration({'vlan_id':2101,'access_ports':['ether24']})['vlan_id']==2101
    assert vlan_configuration({'vlan_id':2102,'tagged_ports':['ether2','ether4']})['tagged_ports']==['ether2','ether4']
