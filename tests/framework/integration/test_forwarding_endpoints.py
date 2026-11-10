"""Real finite TCP processes on loopback, independent of DUT/SSH/hardware."""
import hashlib
import importlib.util
import json
from pathlib import Path
import socket
import subprocess
import sys

import pytest
from fone_testing.infrastructure.transports.json_process import JsonProcess
from fone_testing.runtime.paths import AGENTS_ROOT

AGENT=AGENTS_ROOT/'forwarding.py'


def start(request):
    return JsonProcess([sys.executable,str(AGENT),json.dumps(request)],timeout=4)


def test_real_endpoint_processes_deliver_complete_matching_payloads():
    request={'role':'server','address':'127.0.0.1','port':0,'size':1024*1024,'nonce':'ab'*32}
    with start(request) as server:
        port=server.read()['port']
        with start({**request,'role':'client','port':port,'destination':'127.0.0.1'}) as client:
            sent=client.read();client.finish()
        received=server.read();server.finish()
    assert sent==received and sent['bytes']==1024*1024
    assert len(sent['sha256'])==64


@pytest.mark.parametrize('wrong_nonce',[False,True])
def test_truncated_or_foreign_flow_cannot_be_reported_as_a_complete_transfer(wrong_nonce):
    request={'role':'server','address':'127.0.0.1','port':0,'size':1024,'nonce':'ab'*32}
    with start(request) as server:
        port=server.read()['port']
        with socket.create_connection(('127.0.0.1',port),timeout=1) as conn:
            conn.sendall(bytes.fromhex(('cd' if wrong_nonce else 'ab')*32)+b'truncated')
        with pytest.raises(RuntimeError,match='Unexpected transfer peer|Truncated transfer'):
            server.read()


def test_receiver_exits_on_invalid_size_without_binding_a_server():
    request={'role':'server','address':'127.0.0.1','port':0,'size':9*1024*1024,'nonce':'ab'*32}
    with start(request) as process:
        with pytest.raises(RuntimeError,match='Invalid functional transfer size'):process.read()


def test_flow_filter_rejects_other_addresses_ports_and_non_tcp_payloads():
    spec=importlib.util.spec_from_file_location('flow_agent',AGENT)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    source,destination=socket.inet_aton('192.0.2.1'),socket.inet_aton('192.0.2.2')
    ip=bytearray(20);ip[0]=0x45;ip[9]=6;ip[2:4]=(44).to_bytes(2,'big');ip[12:16]=source;ip[16:20]=destination
    tcp=bytearray(20);tcp[2:4]=(5000).to_bytes(2,'big');tcp[12]=0x50
    packet=b'\x00'*12+b'\x08\x00'+ip+tcp+b'data'
    assert module.flow(packet,source,destination,5000)==4
    assert module.flow(packet,source,destination,5001)==0
    assert module.flow(packet,destination,source,5000)==0
    ip[9]=17
    assert module.flow(b'\x00'*12+b'\x08\x00'+ip+tcp+b'data',source,destination,5000)==0


def test_observer_requires_syn_and_unique_contiguous_tcp_bytes():
    spec=importlib.util.spec_from_file_location('coverage_agent',AGENT)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    stream=module.Coverage()
    def add(seq,size,syn=False,port=5001):stream.add({'seq':seq,'bytes':size,'syn':syn,'source_port':port})
    add(101,100)
    assert stream.contiguous==0
    add(100,0,syn=True)
    add(201,100)
    assert stream.contiguous==0  # A gap cannot be hidden by a large packet count.
    add(101,100)
    assert stream.contiguous==200
    for _ in range(20):add(101,100)
    assert stream.contiguous==200
    add(301,100,port=5002)
    assert stream.contiguous==200
    add(301,100)
    assert stream.contiguous==400-100
