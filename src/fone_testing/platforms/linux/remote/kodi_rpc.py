"""Control the shipped Kodi session locally on the booted MediaBox."""
import codecs
import json
import socket
import sys




def rpc(method, **params):
    request = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}
    decoder = json.JSONDecoder()
    utf8 = codecs.getincrementaldecoder('utf-8')()
    buffer = ''
    with socket.create_connection(('127.0.0.1', 9090), timeout=3) as connection:
        connection.sendall((json.dumps(request) + '\n').encode())
        while chunk := connection.recv(8192):
            buffer += utf8.decode(chunk)
            while buffer.strip():
                buffer = buffer.lstrip()
                try:
                    reply, end = decoder.raw_decode(buffer)
                except ValueError:
                    break
                buffer = buffer[end:]
                if reply.get('id') == 1:
                    if 'error' in reply:
                        raise RuntimeError(f'{method}: {reply["error"]}')
                    return reply['result']
    raise RuntimeError(f'{method}: Kodi closed JSON-RPC')


if __name__ == '__main__':
    request = json.load(sys.stdin)
    print(json.dumps(rpc(request['method'], **request.get('params', {}))))
