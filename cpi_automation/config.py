"""Loads SAP CPI tenant / OAuth configuration from environment (.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

_REQUIRED_VARS = (
    "CPI_OAUTH_TOKEN_URL",
    "CPI_OAUTH_CLIENT_ID",
    "CPI_OAUTH_CLIENT_SECRET",
    "CPI_API_BASE_URL",
)


@dataclass
class Settings:
    oauth_token_url: str
    oauth_client_id: str
    oauth_client_secret: str
    api_base_url: str

    @staticmethod
    def load() -> "Settings":
        load_dotenv()
        missing = [k for k in _REQUIRED_VARS if not os.environ.get(k)]
        if missing:
            raise RuntimeError(
                "Missing required environment variables: " + ", ".join(missing) +
                ". Copy .env.example to .env and fill in the values from your "
                "Process Integration Runtime service key -- see docs/credential_setup.md."
            )
        return Settings(
            oauth_token_url=os.environ["CPI_OAUTH_TOKEN_URL"],
            oauth_client_id=os.environ["CPI_OAUTH_CLIENT_ID"],
            oauth_client_secret=os.environ["CPI_OAUTH_CLIENT_SECRET"],
            api_base_url=os.environ["CPI_API_BASE_URL"].rstrip("/"),
        )
