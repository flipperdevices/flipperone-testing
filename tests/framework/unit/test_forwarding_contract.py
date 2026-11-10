from copy import deepcopy
import pytest
from fone_testing.domains.networking.forwarding.operations import configuration, peer_argv


def topology(tmp_path):
    key,hosts=tmp_path/'key',tmp_path/'known_hosts'
    key.write_text('synthetic-key');hosts.write_text('synthetic-hosts')
    def peer(address,management,interface):
        return {'address':address,'interface':interface,'ssh':{'address':management,'username':'qa',
                'identity':str(key),'known_hosts':str(hosts)}}
    return {'schema':1,'mode':'lan-bridge','dut':{'ethernet':'end1','wifi':'wlan0'},
            'wired':peer('192.168.50.10','192.0.2.10','eth1'),
            'wireless':peer('192.168.50.20','192.0.2.20','wlan0')}


@pytest.mark.parametrize('mutation',[
    lambda q:q.update(mode='unknown'),
    lambda q:q['dut'].update(wifi='end1'),
    lambda q:q['wired'].update(address='not-an-address'),
    lambda q:q['wired']['ssh'].update(username='qa;echo unsafe'),
    lambda q:q['wireless']['ssh'].update(address='192.0.2.10'),
    lambda q:q['wired']['ssh'].update(known_hosts='/does-not-exist'),
    lambda q:q['dut'].update(ethernet='eth0;false'),
])
def test_forwarding_does_not_guess_endpoints_or_accept_unsafe_topology(tmp_path,mutation):
    value=topology(tmp_path);mutation(value)
    with pytest.raises((ValueError,KeyError)):configuration(value)


def test_peer_connections_pin_host_keys_and_pass_quoted_argv(tmp_path):
    peer=configuration(topology(tmp_path))['wired']
    argv=peer_argv(peer,['python3','-c','print("argument with spaces")'])
    assert 'StrictHostKeyChecking=yes' in argv and 'BatchMode=yes' in argv
    assert 'IdentitiesOnly=yes' in argv
    import shlex
    assert shlex.split(argv[-1])==['python3','-c','print("argument with spaces")']
