"""The connection test of the config page: each mempool endpoint, and the websocket."""

import base64
import os
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor

import requests
from requests.auth import HTTPBasicAuth

from utils.technical_config import build_mempool_api_url, build_mempool_proxies

ENDPOINTS = (
    ('Block height', '/blocks/tip/height'),
    ('Price API', '/v1/prices'),
    ('Fee data', '/v1/fees/recommended'),
    ('Network stats', '/v1/mining/hashrate/1m'),
    ('Wallet API', '/v1/validate-address/1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa'),
)

STATUS_HINTS = {
    401: 'Authentication required — check username/password in Advanced settings.',
    403: 'Access forbidden — your mempool may require auth or IP whitelisting.',
    404: 'Endpoint not found — this feature may not be supported by your mempool backend (Electrs vs full Mempool.space).',
    502: 'Bad gateway — mempool backend may be down or Electrum connection is broken.',
    503: 'Service unavailable — mempool service may still be starting up.',
}


class MempoolCheck:
    """Tests the mempool instance that a config points at."""

    def __init__(self, config):
        self.config = config
        self.host = config.get('mempool_host', '127.0.0.1')
        self.rest_port = config.get('mempool_rest_port', 4081)
        self.ws_port = config.get('mempool_ws_port', 8999)
        self.ws_path = config.get('mempool_ws_path', '/api/v1/ws')
        self.tls = config.get('mempool_use_https', False)
        self.verify_ssl = config.get('mempool_verify_ssl', True)
        username = config.get('mempool_username', '')
        password = config.get('mempool_password', '')
        self.login = (username, password) if username and password else None
        # The route the app itself uses. Tor adds 1-4 s per request, so the
        # clearnet timeouts would report a healthy onion service as timing out.
        self.proxies = build_mempool_proxies(config)
        self.rest_timeout = (10, 25) if self.proxies else (3, 5)
        self.ws_timeout = (20, 20) if self.proxies else (3, 5)
        self.ws_url = f"{'wss' if self.tls else 'ws'}://{self.host}:{self.ws_port}{self.ws_path}"

    def run(self):
        """Every check, in the order they are listed."""
        base_url = build_mempool_api_url(self.host, self.rest_port, self.tls)
        with ThreadPoolExecutor(max_workers=len(ENDPOINTS) + 1) as pool:
            checks = [pool.submit(self._check_endpoint, name, base_url + path)
                      for name, path in ENDPOINTS]
            checks.append(pool.submit(self._check_websocket))
            return [check.result() for check in checks]

    def _check_endpoint(self, name, url):
        result = {'name': name, 'url': url, 'ok': False}
        started = time.time()
        try:
            response = requests.get(url, timeout=self.rest_timeout, verify=self.verify_ssl,
                                    auth=HTTPBasicAuth(*self.login) if self.login else None,
                                    proxies=self.proxies)
        except Exception as e:
            return {**result, 'error': self._describe(e)}
        result.update(ok=response.ok, latency_ms=_ms_since(started),
                      detail=f'HTTP {response.status_code}')
        if not response.ok:
            hint = STATUS_HINTS.get(response.status_code)
            body = (response.text or '')[:200].strip()
            result['error'] = (f'HTTP {response.status_code}' + (f' — {hint}' if hint else '')
                               + (f'\nResponse: {body}' if body else ''))
        return result

    def _describe(self, error):
        """What a failed request means for whoever set the host up."""
        errors = requests.exceptions
        if isinstance(error, errors.ConnectTimeout):
            advice = ('is the Tor daemon running and reachable?' if self.proxies
                      else 'check host/port and firewall rules.')
            return f'Connection timed out ({self.rest_timeout[0]} s) — {advice}'
        if isinstance(error, errors.ReadTimeout):
            advice = ('slow Tor circuit, or the onion service is down.' if self.proxies
                      else 'mempool may be overloaded.')
            return f'Server connected but response timed out ({self.rest_timeout[1]} s) — {advice}'
        if isinstance(error, errors.SSLError):
            return f'SSL error: {str(error)[:150]} — try disabling "Verify SSL" in Advanced settings.'
        if isinstance(error, errors.ConnectionError):
            return f'Connection refused — is mempool running at {self.host}:{self.rest_port}? ({str(error)[:80]})'
        return str(error)[:200]

    def _check_websocket(self):
        result = {'name': 'WebSocket', 'url': self.ws_url, 'ok': False}
        started = time.time()
        try:
            status = self._websocket_handshake()
        except Exception as e:
            return {**result, 'error': str(e)[:120]}
        if ' 101 ' not in status:
            return {**result, 'error': status or 'No response from server'}
        return {**result, 'ok': True, 'latency_ms': _ms_since(started),
                'detail': '101 Switching Protocols'}

    def _websocket_handshake(self):
        """Ask for a websocket and return the status line of the answer."""
        headers = [
            f"GET {self.ws_path or '/api/v1/ws'} HTTP/1.1",
            f'Host: {self.host}:{self.ws_port}',
            'Upgrade: websocket',
            'Connection: Upgrade',
            f'Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}',
            'Sec-WebSocket-Version: 13',
        ]
        if self.login:
            headers.append('Authorization: Basic '
                           + base64.b64encode(':'.join(self.login).encode()).decode())

        with self._connect() as connection:
            connection.sendall(('\r\n'.join(headers) + '\r\n\r\n').encode())
            connection.settimeout(self.ws_timeout[1])
            answer = b''
            while b'\r\n\r\n' not in answer:
                chunk = connection.recv(2048)
                if not chunk:
                    break
                answer += chunk
        return answer.decode('utf-8', errors='replace').split('\r\n')[0]

    def _connect(self):
        """A socket to the websocket port, through Tor and TLS where configured."""
        address = (self.host, int(self.ws_port))
        if self.proxies:
            # A plain socket ignores the SOCKS proxy entirely and would try to
            # resolve the .onion locally, which always fails. rdns=True keeps
            # resolution on the Tor side.
            import socks
            connection = socks.socksocket()
            connection.set_proxy(socks.SOCKS5,
                                 self.config.get('tor_socks_host', '127.0.0.1'),
                                 int(self.config.get('tor_socks_port', 9050)),
                                 rdns=True)
            connection.settimeout(self.ws_timeout[0])
            connection.connect(address)
        else:
            connection = socket.create_connection(address, timeout=self.ws_timeout[0])
        if not self.tls:
            return connection

        context = ssl.create_default_context()
        # create_default_context() still permits TLS 1.0/1.1; pin the floor to
        # 1.2. Independent of verify_ssl, which only controls certificate
        # checking for self-signed mempool instances.
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        if not self.verify_ssl:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        return context.wrap_socket(connection, server_hostname=self.host)


def _ms_since(started):
    return round((time.time() - started) * 1000)
