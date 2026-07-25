"""
Thin wrapper around the SAP Cloud Integration "Integration Content" OData
V2 API (base path .../api/v1) -- the same API SAP's own Web UI uses to
manage packages and flows.

Entities used here:
  IntegrationPackages
  IntegrationDesigntimeArtifacts
  DeployIntegrationDesigntimeArtifact (function import)
  IntegrationRuntimeArtifacts
  MessageProcessingLogs
  KeystoreEntries

Trace/log-level is deliberately NOT here: this tenant's own $metadata was
checked for a settable log-level property or a relevant FunctionImport,
and neither exists on the public Content API (only Deploy/Validate,
Retry/MoveMessagingMessages, archiving, external logging, queue control).
Enabling trace is a Web UI-only action -- see docs/architecture.md.
"""
from __future__ import annotations

import base64
import re
import time
from datetime import datetime, timedelta, timezone

import requests

from .auth import TokenProvider
from .config import Settings


class CpiApiError(RuntimeError):
    def __init__(self, response: requests.Response):
        self.status_code = response.status_code
        self.body = response.text
        super().__init__(f"CPI API call failed [{response.status_code}]: {response.text[:500]}")


class CpiClient:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or Settings.load()
        self.tokens = TokenProvider(self.settings)

    # -- low-level ---------------------------------------------------
    def _headers(self, extra: dict | None = None) -> dict:
        headers = {
            "Authorization": f"Bearer {self.tokens.get_token()}",
            "Accept": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def _get_csrf_token(self) -> tuple[str, dict]:
        """Write endpoints require a CSRF token fetched via GET with
        'X-CSRF-Token: Fetch'; the token + session cookie are then replayed
        on the POST/PUT."""
        resp = requests.get(
            f"{self.settings.api_base_url}/IntegrationPackages",
            headers=self._headers({"X-CSRF-Token": "Fetch"}),
            timeout=30,
        )
        resp.raise_for_status()
        return resp.headers.get("X-CSRF-Token", ""), resp.cookies.get_dict()

    # -- packages ---------------------------------------------------
    def package_exists(self, package_id: str) -> bool:
        resp = requests.get(
            f"{self.settings.api_base_url}/IntegrationPackages('{package_id}')",
            headers=self._headers(),
            timeout=30,
        )
        return resp.status_code == 200

    def ensure_package(self, package_id: str, name: str, short_text: str = "") -> None:
        if self.package_exists(package_id):
            return
        csrf, cookies = self._get_csrf_token()
        resp = requests.post(
            f"{self.settings.api_base_url}/IntegrationPackages",
            headers=self._headers({"X-CSRF-Token": csrf, "Content-Type": "application/json"}),
            cookies=cookies,
            json={
                "Id": package_id,
                "Name": name,
                "ShortText": short_text or name,
                "Version": "1.0.0",
            },
            timeout=30,
        )
        if resp.status_code not in (201, 202):
            raise CpiApiError(resp)

    # -- design-time artifacts (iFlows) -------------------------------
    def artifact_exists(self, artifact_id: str) -> bool:
        resp = requests.get(
            f"{self.settings.api_base_url}/IntegrationDesigntimeArtifacts(Id='{artifact_id}',Version='active')",
            headers=self._headers(),
            timeout=30,
        )
        return resp.status_code == 200

    def upsert_artifact(self, artifact_id: str, name: str, package_id: str, zip_bytes: bytes) -> None:
        content_b64 = base64.b64encode(zip_bytes).decode("ascii")
        csrf, cookies = self._get_csrf_token()
        body = {
            "Name": name,
            "Id": artifact_id,
            "PackageId": package_id,
            "ArtifactContent": content_b64,
        }
        if self.artifact_exists(artifact_id):
            resp = requests.put(
                f"{self.settings.api_base_url}/IntegrationDesigntimeArtifacts(Id='{artifact_id}',Version='active')",
                headers=self._headers({"X-CSRF-Token": csrf, "Content-Type": "application/json"}),
                cookies=cookies,
                json=body,
                timeout=60,
            )
        else:
            resp = requests.post(
                f"{self.settings.api_base_url}/IntegrationDesigntimeArtifacts",
                headers=self._headers({"X-CSRF-Token": csrf, "Content-Type": "application/json"}),
                cookies=cookies,
                json=body,
                timeout=60,
            )
        if resp.status_code not in (200, 201, 202):
            raise CpiApiError(resp)

    def deploy_artifact(self, artifact_id: str) -> None:
        csrf, cookies = self._get_csrf_token()
        resp = requests.post(
            f"{self.settings.api_base_url}/DeployIntegrationDesigntimeArtifact"
            f"?Id='{artifact_id}'&Version='active'",
            headers=self._headers({"X-CSRF-Token": csrf}),
            cookies=cookies,
            timeout=60,
        )
        if resp.status_code not in (200, 202):
            raise CpiApiError(resp)

    def wait_for_deployment(self, artifact_id: str, timeout_seconds: int = 180) -> str:
        deadline = time.time() + timeout_seconds
        last_status = "UNKNOWN"
        while time.time() < deadline:
            resp = requests.get(
                f"{self.settings.api_base_url}/IntegrationRuntimeArtifacts('{artifact_id}')",
                headers=self._headers(),
                timeout=30,
            )
            if resp.status_code == 200:
                last_status = resp.json().get("d", {}).get("Status", "UNKNOWN")
                if last_status in ("STARTED", "ERROR"):
                    return last_status
            time.sleep(5)
        return last_status

    # -- monitoring ------------------------------------------------------
    @staticmethod
    def _parse_odata_date(value: str | None) -> datetime | None:
        """OData v2 wraps dates as '/Date(<epoch-ms>)/'."""
        if not value:
            return None
        m = re.match(r"/Date\((-?\d+)\)/", value)
        if not m:
            return None
        return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc)

    def get_message_processing_logs(self, *, hours: int = 24, status: str | None = None,
                                     integration_flow: str | None = None) -> list[dict]:
        """Message processing logs (Monitor > Integrations) from the last
        `hours`. Verified live: returns an empty list cleanly when there's
        no traffic in the window, rather than an error."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")
        filters = [f"LogEnd ge datetime'{cutoff}'"]
        if status:
            filters.append(f"Status eq '{status}'")
        if integration_flow:
            filters.append(f"IntegrationFlowName eq '{integration_flow}'")
        resp = requests.get(
            f"{self.settings.api_base_url}/MessageProcessingLogs",
            headers=self._headers(),
            params={"$filter": " and ".join(filters), "$orderby": "LogEnd desc"},
            timeout=60,
        )
        if resp.status_code != 200:
            raise CpiApiError(resp)
        results = resp.json().get("d", {}).get("results", [])
        for r in results:
            r["LogStart"] = self._parse_odata_date(r.get("LogStart"))
            r["LogEnd"] = self._parse_odata_date(r.get("LogEnd"))
        return results

    def get_expiring_certificates(self, *, days: int = 30) -> list[dict]:
        """Keystore entries (Security Material > Keystore) whose
        ValidNotAfter falls within `days`. Filtered client-side rather
        than via $filter -- this tenant's KeystoreEntries rejects even
        $top as an unsupported query option, so query-option support
        looks limited and isn't worth relying on here."""
        resp = requests.get(
            f"{self.settings.api_base_url}/KeystoreEntries",
            headers=self._headers(),
            timeout=60,
        )
        if resp.status_code != 200:
            raise CpiApiError(resp)
        cutoff = datetime.now(timezone.utc) + timedelta(days=days)
        expiring = []
        for entry in resp.json().get("d", {}).get("results", []):
            valid_until = self._parse_odata_date(entry.get("ValidNotAfter"))
            if valid_until and valid_until <= cutoff:
                entry["ValidNotAfter"] = valid_until
                entry["ValidNotBefore"] = self._parse_odata_date(entry.get("ValidNotBefore"))
                expiring.append(entry)
        return sorted(expiring, key=lambda e: e["ValidNotAfter"])
