"""A thin client for the RouterOS REST resource methods."""

from collections.abc import Mapping
from ssl import SSLContext

import httpx


class MikroTik:
    """Call RouterOS with resource paths such as `/interface/wifi`."""

    def __init__(self, url: str, *, username: str, password: str, timeout: float = 10,
                 verify: bool | SSLContext = True, transport: httpx.BaseTransport | None = None):
        self._url = httpx.URL(url)
        if (
            self._url.scheme not in ('http', 'https')
            or not self._url.host
            or self._url.path.rstrip('/') not in ('', '/rest')
            or self._url.userinfo or self._url.query or self._url.fragment
        ):
            raise ValueError('Use a router URL with an optional /rest suffix')
        self._client = httpx.Client(
            auth=(username, password), timeout=timeout, verify=verify, transport=transport,
            trust_env=False,
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        self._client.close()

    def get(self, path: str, *, params: Mapping[str, str] | None = None) -> dict | list:
        return self._request('GET', path, params=params)

    def create(self, path: str, fields: Mapping[str, object]) -> dict:
        return self._request('PUT', path, fields=fields)

    def update(self, path: str, fields: Mapping[str, object]) -> dict:
        return self._request('PATCH', path, fields=fields)

    def delete(self, path: str) -> None:
        self._request('DELETE', path)

    def command(self, path: str, fields: Mapping[str, object], *, timeout: float = 10) -> dict | list:
        return self._request('POST', path, fields=fields, timeout=timeout)

    def _request(self, method, path, *, params=None, fields=None, **options):
        url = self._url.copy_with(path='/rest/' + path.strip('/'))
        response = self._client.request(
            method, url, params=params, json=dict(fields) if fields is not None else None, **options,
        )
        response.raise_for_status()
        return response.json() if response.content else None
