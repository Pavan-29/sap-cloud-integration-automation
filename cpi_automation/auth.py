"""OAuth2 client-credentials token handling for the CPI API."""
from __future__ import annotations

import time

import requests

from .config import Settings


class TokenProvider:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._token: str | None = None
        self._expires_at: float = 0.0

    def get_token(self) -> str:
        if self._token and time.time() < self._expires_at - 30:
            return self._token
        resp = requests.post(
            self._settings.oauth_token_url,
            data={"grant_type": "client_credentials"},
            auth=(self._settings.oauth_client_id, self._settings.oauth_client_secret),
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json()
        self._token = payload["access_token"]
        self._expires_at = time.time() + int(payload.get("expires_in", 3600))
        return self._token
