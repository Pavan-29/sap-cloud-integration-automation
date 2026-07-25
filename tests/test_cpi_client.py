"""
Protocol-level tests for CpiClient against a local mock of the Cloud
Integration OData API.

This exercises everything the real deploy path does -- OAuth token
fetch, CSRF fetch/replay, POST-vs-PUT upsert selection, base64
ArtifactContent encoding, deploy trigger, runtime status polling --
without needing a tenant. What it deliberately cannot prove is whether
SAP accepts the generated .iflw semantically; only a live deploy shows
that.
"""
from __future__ import annotations

import base64
import io
import json
import sys
import threading
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from cpi_automation.config import Settings
from cpi_automation.cpi_client import CpiApiError, CpiClient

CSRF_VALUE = "test-csrf-token-abc123"


class MockState:
    def __init__(self):
        self.packages: set[str] = set()
        self.artifacts: dict[str, dict] = {}
        self.deployed: list[str] = []
        self.requests: list[dict] = []
        self.token_requests = 0
        self.runtime_status = "STARTED"
        self.message_logs: list[dict] = []
        self.keystore_entries: list[dict] = []


class Handler(BaseHTTPRequestHandler):
    state: MockState = None  # type: ignore[assignment]

    def log_message(self, *args):  # silence test output
        pass

    # -- helpers ------------------------------------------------------
    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _send_json(self, code: int, payload: dict, extra_headers: dict | None = None):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _record(self, method: str, path: str, body: bytes):
        self.state.requests.append({
            "method": method,
            "path": path,
            "auth": self.headers.get("Authorization"),
            "csrf": self.headers.get("X-CSRF-Token"),
            "cookie": self.headers.get("Cookie"),
            "body": body,
        })

    # -- routes -------------------------------------------------------
    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        query = urlparse(self.path).query
        body = self._read_body()
        self._record("POST", path, body)

        if path == "/oauth/token":
            self.state.token_requests += 1
            if not self.headers.get("Authorization", "").startswith("Basic "):
                self._send_json(401, {"error": "missing basic auth"})
                return
            self._send_json(200, {"access_token": "mock-access-token", "expires_in": 3600})
            return

        # every write must carry the CSRF token we handed out
        if self.headers.get("X-CSRF-Token") != CSRF_VALUE:
            self._send_json(403, {"error": "CSRF token missing or invalid"})
            return

        if path == "/api/v1/IntegrationPackages":
            payload = json.loads(body)
            self.state.packages.add(payload["Id"])
            self._send_json(201, {"d": payload})
            return

        if path == "/api/v1/IntegrationDesigntimeArtifacts":
            payload = json.loads(body)
            self.state.artifacts[payload["Id"]] = payload
            self._send_json(201, {"d": {"Id": payload["Id"]}})
            return

        if path == "/api/v1/DeployIntegrationDesigntimeArtifact":
            assert "Id=" in query
            self.state.deployed.append(query)
            self._send_json(202, {"d": {"status": "accepted"}})
            return

        self._send_json(404, {"error": f"no mock route for POST {path}"})

    def do_PUT(self):
        path = unquote(urlparse(self.path).path)
        body = self._read_body()
        self._record("PUT", path, body)

        if self.headers.get("X-CSRF-Token") != CSRF_VALUE:
            self._send_json(403, {"error": "CSRF token missing or invalid"})
            return

        if path.startswith("/api/v1/IntegrationDesigntimeArtifacts(") and "Id='" in path:
            artifact_id = path.split("Id='", 1)[1].split("'", 1)[0]
            self.state.artifacts[artifact_id] = json.loads(body)
            self._send_json(200, {"d": {"Id": artifact_id}})
            return

        self._send_json(404, {"error": f"no mock route for PUT {path}"})

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        query = urlparse(self.path).query
        self._record("GET", path + ("?" + query if query else ""), b"")

        # CSRF fetch handshake
        if path == "/api/v1/IntegrationPackages" and self.headers.get("X-CSRF-Token") == "Fetch":
            self._send_json(200, {"d": {"results": []}}, {
                "X-CSRF-Token": CSRF_VALUE,
                "Set-Cookie": "JSESSIONID=mock-session; Path=/",
            })
            return

        if path.startswith("/api/v1/IntegrationPackages('"):
            pkg_id = path.split("('", 1)[1].split("')", 1)[0]
            if pkg_id in self.state.packages:
                self._send_json(200, {"d": {"Id": pkg_id}})
            else:
                self._send_json(404, {"error": "not found"})
            return

        if path.startswith("/api/v1/IntegrationDesigntimeArtifacts(") and "Id='" in path:
            artifact_id = path.split("Id='", 1)[1].split("'", 1)[0]
            if artifact_id in self.state.artifacts:
                self._send_json(200, {"d": {"Id": artifact_id}})
            else:
                self._send_json(404, {"error": "not found"})
            return

        if path.startswith("/api/v1/IntegrationRuntimeArtifacts('"):
            artifact_id = path.split("('", 1)[1].split("')", 1)[0]
            if artifact_id in [q.split("Id='")[1].split("'")[0] for q in self.state.deployed if "Id='" in q]:
                self._send_json(200, {"d": {"Id": artifact_id, "Status": self.state.runtime_status}})
            else:
                self._send_json(404, {"error": "not deployed"})
            return

        if path == "/api/v1/MessageProcessingLogs":
            self._send_json(200, {"d": {"results": self.state.message_logs}})
            return

        if path == "/api/v1/KeystoreEntries":
            self._send_json(200, {"d": {"results": self.state.keystore_entries}})
            return

        self._send_json(404, {"error": f"no mock route for GET {path}"})


@pytest.fixture
def mock_api():
    state = MockState()
    Handler.state = state
    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    settings = Settings(
        oauth_token_url=f"http://127.0.0.1:{port}/oauth/token",
        oauth_client_id="mock-client",
        oauth_client_secret="mock-secret",
        api_base_url=f"http://127.0.0.1:{port}/api/v1",
    )
    yield settings, state

    server.shutdown()
    server.server_close()


def _sample_zip() -> bytes:
    from cpi_automation.iflow_builder import IFlowBuilder
    from cpi_automation.packager import build_project_zip
    from cpi_automation.spec import Spec

    spec_path = Path(__file__).resolve().parents[1] / "specs" / "example_order_sync.yaml"
    spec = Spec.from_yaml(spec_path)
    xml, resources = IFlowBuilder(spec).build()
    return build_project_zip(spec, xml, resources)


def test_oauth_token_is_fetched_and_reused(mock_api):
    settings, state = mock_api
    client = CpiClient(settings)
    client.package_exists("Anything")
    client.package_exists("AnythingElse")
    # token cached across calls, not refetched per request
    assert state.token_requests == 1
    auth_headers = [r["auth"] for r in state.requests if r["path"].startswith("/api/v1")]
    assert all(h == "Bearer mock-access-token" for h in auth_headers)


def test_ensure_package_creates_when_missing(mock_api):
    settings, state = mock_api
    client = CpiClient(settings)
    assert not client.package_exists("OrderIntegrations")
    client.ensure_package("OrderIntegrations", "Order Integrations", "desc")
    assert "OrderIntegrations" in state.packages
    assert client.package_exists("OrderIntegrations")


def test_ensure_package_is_idempotent(mock_api):
    settings, state = mock_api
    client = CpiClient(settings)
    client.ensure_package("OrderIntegrations", "Order Integrations")
    posts_after_first = len([
        r for r in state.requests if r["method"] == "POST" and r["path"].endswith("IntegrationPackages")
    ])
    client.ensure_package("OrderIntegrations", "Order Integrations")
    posts_after_second = len([
        r for r in state.requests if r["method"] == "POST" and r["path"].endswith("IntegrationPackages")
    ])
    assert posts_after_first == 1
    assert posts_after_second == 1, "existing package must not be re-created"


def test_writes_carry_csrf_token_and_session_cookie(mock_api):
    settings, state = mock_api
    client = CpiClient(settings)
    client.ensure_package("Pkg", "Pkg")
    write = next(r for r in state.requests if r["method"] == "POST" and r["path"].endswith("IntegrationPackages"))
    assert write["csrf"] == CSRF_VALUE
    assert "JSESSIONID=mock-session" in (write["cookie"] or "")


def test_upsert_uses_post_then_put(mock_api):
    settings, state = mock_api
    client = CpiClient(settings)
    zip_bytes = _sample_zip()

    client.upsert_artifact("OrderSync", "Order Sync", "Pkg", zip_bytes)
    methods = [
        r["method"] for r in state.requests
        if "IntegrationDesigntimeArtifacts" in r["path"] and r["method"] in ("POST", "PUT")
    ]
    assert methods == ["POST"], "first upload of a new artifact must POST"

    client.upsert_artifact("OrderSync", "Order Sync", "Pkg", zip_bytes)
    methods = [
        r["method"] for r in state.requests
        if "IntegrationDesigntimeArtifacts" in r["path"] and r["method"] in ("POST", "PUT")
    ]
    assert methods == ["POST", "PUT"], "re-upload of existing artifact must PUT"


def test_uploaded_content_is_base64_zip_containing_valid_iflw(mock_api):
    """The bytes that actually cross the wire must decode to a zip whose
    .iflw parses -- this is the payload SAP will receive."""
    settings, state = mock_api
    client = CpiClient(settings)
    client.upsert_artifact("OrderSync", "Order Sync", "Pkg", _sample_zip())

    post = next(
        r for r in state.requests
        if r["method"] == "POST" and r["path"].endswith("IntegrationDesigntimeArtifacts")
    )
    payload = json.loads(post["body"])
    assert payload["Id"] == "OrderSync"
    assert payload["PackageId"] == "Pkg"

    raw = base64.b64decode(payload["ArtifactContent"])
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        iflw = zf.read("src/main/resources/scenarioflows/integrationflow/OrderSync.iflw")
        root = ET.fromstring(iflw)  # raises if the transmitted XML is malformed
        assert root.tag.endswith("definitions")
        assert "META-INF/MANIFEST.MF" in zf.namelist()


def test_deploy_and_wait_reaches_started(mock_api):
    settings, state = mock_api
    client = CpiClient(settings)
    client.upsert_artifact("OrderSync", "Order Sync", "Pkg", _sample_zip())
    client.deploy_artifact("OrderSync")
    assert any("Id='OrderSync'" in q for q in state.deployed)
    assert client.wait_for_deployment("OrderSync", timeout_seconds=10) == "STARTED"


def test_deploy_surfaces_error_status(mock_api):
    settings, state = mock_api
    state.runtime_status = "ERROR"
    client = CpiClient(settings)
    client.upsert_artifact("OrderSync", "Order Sync", "Pkg", _sample_zip())
    client.deploy_artifact("OrderSync")
    assert client.wait_for_deployment("OrderSync", timeout_seconds=10) == "ERROR"


def test_api_error_is_raised_with_status_and_body(mock_api):
    """A rejected write must raise CpiApiError carrying the tenant's
    response, not fail silently -- this is what surfaces a 403 from
    missing service-key roles."""
    settings, state = mock_api
    client = CpiClient(settings)

    import cpi_automation.cpi_client as mod
    original = mod.CpiClient._get_csrf_token
    mod.CpiClient._get_csrf_token = lambda self: ("wrong-token", {})
    try:
        with pytest.raises(CpiApiError) as excinfo:
            client.ensure_package("Pkg", "Pkg")
        assert excinfo.value.status_code == 403
        assert "CSRF" in excinfo.value.body
    finally:
        mod.CpiClient._get_csrf_token = original


# -- monitoring: message processing logs -------------------------------

def _odata_date(dt) -> str:
    return f"/Date({int(dt.timestamp() * 1000)})/"


def test_get_message_processing_logs_empty_is_not_an_error(mock_api):
    """Verified live: an empty result set for a quiet tenant must come
    back as [], not raise -- this is the common case for a new flow."""
    settings, state = mock_api
    client = CpiClient(settings)
    assert client.get_message_processing_logs(hours=24) == []


def test_get_message_processing_logs_parses_odata_dates(mock_api):
    import datetime as dt
    settings, state = mock_api
    now = dt.datetime.now(dt.timezone.utc)
    state.message_logs = [{
        "MessageGuid": "abc-123",
        "IntegrationFlowName": "OrderSync",
        "Status": "COMPLETED",
        "LogStart": _odata_date(now - dt.timedelta(seconds=2)),
        "LogEnd": _odata_date(now),
    }]
    client = CpiClient(settings)
    logs = client.get_message_processing_logs(hours=24)
    assert len(logs) == 1
    assert logs[0]["Status"] == "COMPLETED"
    assert isinstance(logs[0]["LogEnd"], dt.datetime)
    assert logs[0]["LogEnd"].tzinfo is not None


def test_get_message_processing_logs_sends_hours_filter(mock_api):
    settings, state = mock_api
    client = CpiClient(settings)
    client.get_message_processing_logs(hours=6, status="ERROR", integration_flow="OrderSync")
    req = next(r for r in state.requests if r["path"].startswith("/api/v1/MessageProcessingLogs"))
    assert "LogEnd+ge+datetime" in req["path"] or "LogEnd ge datetime" in req["path"].replace("+", " ")
    assert "Status" in req["path"]
    assert "OrderSync" in req["path"]


# -- monitoring: certificate expiry --------------------------------------

def test_get_expiring_certificates_filters_by_window(mock_api):
    """Verified live against a real tenant's KeystoreEntries -- this
    reproduces that shape with a near-future and a far-future cert."""
    import datetime as dt
    settings, state = mock_api
    now = dt.datetime.now(dt.timezone.utc)
    state.keystore_entries = [
        {"Alias": "expiring-soon", "ValidNotAfter": _odata_date(now + dt.timedelta(days=10)),
         "ValidNotBefore": _odata_date(now - dt.timedelta(days=300))},
        {"Alias": "expires-later", "ValidNotAfter": _odata_date(now + dt.timedelta(days=900)),
         "ValidNotBefore": _odata_date(now - dt.timedelta(days=10))},
    ]
    client = CpiClient(settings)

    within_30 = client.get_expiring_certificates(days=30)
    assert [c["Alias"] for c in within_30] == ["expiring-soon"]

    within_1000 = client.get_expiring_certificates(days=1000)
    assert {c["Alias"] for c in within_1000} == {"expiring-soon", "expires-later"}


def test_get_expiring_certificates_sorted_soonest_first(mock_api):
    import datetime as dt
    settings, state = mock_api
    now = dt.datetime.now(dt.timezone.utc)
    state.keystore_entries = [
        {"Alias": "later", "ValidNotAfter": _odata_date(now + dt.timedelta(days=25))},
        {"Alias": "sooner", "ValidNotAfter": _odata_date(now + dt.timedelta(days=5))},
    ]
    client = CpiClient(settings)
    certs = client.get_expiring_certificates(days=30)
    assert [c["Alias"] for c in certs] == ["sooner", "later"]


def test_get_expiring_certificates_none_expiring_returns_empty(mock_api):
    settings, state = mock_api
    client = CpiClient(settings)
    assert client.get_expiring_certificates(days=30) == []
