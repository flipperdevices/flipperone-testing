"""MikroTik Wi-Fi operations over RouterOS REST."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from ssl import SSLContext
from uuid import uuid4

import httpx

from fone_testing.runtime.errors import Failure


WIFI_MENU = '/interface/wifi'
SECURITY = {
    'open': ('', 'disabled'), 'wpa2': ('wpa2-psk', 'allowed'), 'wpa3': ('wpa3-psk', 'required'),
    'wpa2-wpa3': ('wpa2-psk,wpa3-psk', 'allowed'), 'owe': ('owe', 'required'),
}


def security_fields(security, passphrase):
    auth, pmf = SECURITY[security]
    return {'security.authentication-types': auth, 'security.management-protection': pmf,
            'security.passphrase': passphrase, 'security.encryption': 'ccmp', 'security.wps': 'disable'}


@dataclass(frozen=True)
class AccessPoint:
    id: str
    bssid: str


class MikroTik:
    """Manage Wi-Fi access points and provide REST transport for router workflows."""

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

    @contextmanager
    def create_access_point(self, *, name: str, radio: str, bridge: str, ssid: str,
                            security: str = 'wpa2', passphrase: str = '', hidden: bool = False) -> Iterator[AccessPoint]:
        """Create an AP, confirm its identity, and remove it on scope exit."""
        with self.temporary_record(WIFI_MENU, {
            'name': name, 'master-interface': radio,
            'configuration.mode': 'ap', 'configuration.ssid': ssid, 'configuration.hide-ssid': hidden,
            **security_fields(security, passphrase), 'security.ft': False, 'security.ft-over-ds': False,
            'datapath.bridge': bridge, 'datapath.client-isolation': True, 'disabled': False,
        }) as ap_id:
            yield self._read_access_point(ap_id, ssid=ssid)

    def configure_access_point(self, ap_id: str, *, ssid: str | None = None, name: str | None = None,
                               passphrase: str | None = None, hidden: bool | None = None) -> AccessPoint:
        """Update the supplied fields together and read back the AP identity."""
        settings = {'configuration.ssid': ssid, 'name': name, 'security.passphrase': passphrase,
                    'configuration.hide-ssid': hidden}
        fields = {key: value for key, value in settings.items() if value is not None}
        if fields:
            self.update(f'{WIFI_MENU}/{ap_id}', fields)
        return self._read_access_point(ap_id, ssid=ssid, name=name)

    def disable_access_point(self, ap_id: str) -> None:
        self.update(f'{WIFI_MENU}/{ap_id}', {'disabled': True})

    def enable_access_point(self, ap_id: str) -> AccessPoint:
        self.update(f'{WIFI_MENU}/{ap_id}', {'disabled': False})
        return self._read_access_point(ap_id)

    def _read_access_point(self, ap_id: str, *, ssid: str | None = None,
                           name: str | None = None) -> AccessPoint:
        observed = self.get(f'{WIFI_MENU}/{ap_id}', params={'.proplist': 'name,configuration.ssid,mac-address'})
        if (not observed.get('mac-address')
                or (ssid is not None and observed.get('configuration.ssid') != ssid)
                or (name is not None and observed.get('name') != name)):
            raise Failure('The router did not confirm the Wi-Fi access point identity')
        return AccessPoint(ap_id, observed['mac-address'].lower())

    @contextmanager
    def temporary_record(self, menu: str, fields: Mapping[str, object]) -> Iterator[str]:
        owner = 'fo-system-testing/rest/' + uuid4().hex
        try:
            record = self.create(menu, {**fields, 'comment': owner})
            yield record['.id']
        finally:
            # Search by ownership even if a write completed without a reply.
            self.remove_owned(menu, owner)

    def remove_owned(self, menu: str, owner: str) -> None:
        records = self.get(menu, params={'comment': owner, '.proplist': '.id,comment'})
        for record in records:
            if record.get('comment') == owner:
                self.delete(f"{menu}/{record['.id']}")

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
