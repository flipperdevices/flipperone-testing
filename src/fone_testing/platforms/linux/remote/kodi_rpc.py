"""Control the shipped Kodi session locally on the booted MediaBox."""
import codecs
import json
import socket
import sys
import time

RPC_SECONDS = 3
MAX_REPLY_BYTES = 2 * 1024 * 1024




def rpc(method, **params):
    request = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}
    decoder = json.JSONDecoder()
    utf8 = codecs.getincrementaldecoder('utf-8')()
    buffer = ''
    deadline = time.monotonic() + RPC_SECONDS
    with socket.create_connection(('127.0.0.1', 9090), timeout=RPC_SECONDS) as connection:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f'{method}: Kodi JSON-RPC deadline exceeded')
        connection.settimeout(remaining)
        connection.sendall((json.dumps(request) + '\n').encode())
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f'{method}: Kodi JSON-RPC deadline exceeded')
            connection.settimeout(remaining)
            chunk = connection.recv(8192)
            if not chunk:
                break
            buffer += utf8.decode(chunk)
            if len(buffer.encode('utf-8')) > MAX_REPLY_BYTES:
                raise ValueError(f'{method}: Kodi JSON-RPC reply exceeds size limit')
            while buffer.strip():
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'{method}: Kodi JSON-RPC deadline exceeded')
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
