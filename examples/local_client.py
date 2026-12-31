"""A minimal signed client for an Agory server on loopback. Python standard library only."""

import base64
import hmac
import json
import os
import time
from datetime import UTC, datetime
from http.client import HTTPConnection
from typing import Any


class LocalClient:
    def __init__(self, api_key: str, secret: str, passphrase: str, *, port: int = 8000):
        self.api_key = api_key
        self.passphrase = passphrase
        self.secret = secret.encode()
        self.port = port

    def _sign(self, payload: bytes) -> str:
        return base64.b64encode(hmac.digest(self.secret, payload, 'sha256')).decode()

    def login_frame(self) -> dict[str, Any]:
        """Send this JSON object first on a private WebSocket."""
        stamp = str(int(time.time()))
        proof = self._sign(stamp.encode() + b'GET/users/self/verify')
        return {
            'op': 'login',
            'args': [
                {
                    'apiKey': self.api_key,
                    'passphrase': self.passphrase,
                    'timestamp': stamp,
                    'sign': proof,
                }
            ],
        }

    def request(
        self, target: str, body: object | None = None, *, command_id: str | None = None
    ) -> dict[str, Any]:
        """Include the encoded query in target. Sign the same bytes used for the request."""
        if not target.startswith('/api/v5/'):
            raise ValueError('Expected a local v5 path')
        stamp = datetime.now(UTC).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        method = 'GET' if body is None else 'POST'
        raw = b'' if body is None else json.dumps(body, separators=(',', ':')).encode()
        headers = {
            'Content-Type': 'application/json',
            'OK-ACCESS-KEY': self.api_key,
            'OK-ACCESS-PASSPHRASE': self.passphrase,
            'OK-ACCESS-TIMESTAMP': stamp,
            'OK-ACCESS-SIGN': self._sign((stamp + method + target).encode() + raw),
        }
        if command_id:
            headers['Idempotency-Key'] = command_id
        connection = HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            connection.request(method, target, body=raw, headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError(f'HTTP {response.status}')
            return json.loads(response.read())
        finally:
            connection.close()


if __name__ == '__main__':
    client = LocalClient(
        os.environ['AGORY_API_KEY'],
        os.environ['AGORY_SECRET_KEY'],
        os.environ['AGORY_PASSPHRASE'],
        port=int(os.environ.get('AGORY_PORT', '8000')),
    )
    print(json.dumps(client.request('/api/v5/account/balance?ccy=USDT'), indent=2))  # noqa: T201 - local CLI example
