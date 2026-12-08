"""Acceptance tests for D2: IVS baseline persistence, degraded mode, and on-demand verification.

Uses a real local HTTP server (http.server.ThreadingHTTPServer) implementing the
IVS 0.1.0 contract rather than mocking internal Python client functions.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = [pytest.mark.acceptance, pytest.mark.db]


class _FakeIVSState:
    def __init__(self, *, require_token: bool = False, expected_token: str = "secret-ivs-token"):
        self.require_token = require_token
        self.expected_token = expected_token
        self.baselines: dict[str, dict] = {}
        self.counter = 0


def _start_ivs_http_server(
    *, require_token: bool = False, expected_token: str = "secret-ivs-token"
):
    state = _FakeIVSState(require_token=require_token, expected_token=expected_token)

    class IVSHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # silence test output
            return

        def _send_json(self, code: int, body: dict):
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            if state.require_token:
                got = self.headers.get("X-Integrity-Token", "")
                if got != state.expected_token:
                    self._send_json(401, {"detail": "Invalid or missing X-Integrity-Token"})
                    return

            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))

            if self.path == "/v1/baselines":
                state.counter += 1
                baseline_id = f"bl_test_{state.counter:04d}"
                state.baselines[baseline_id] = {
                    "tenant_id": payload["tenant_id"],
                    "sha256": payload["object"]["sha256"],
                }
                self._send_json(
                    200,
                    {
                        "contract_version": "0.1.0",
                        "baseline_id": baseline_id,
                        "status": "registered",
                    },
                )
                return

            if self.path == "/v1/verifications":
                baseline_id = payload.get("baseline_id")
                record = state.baselines.get(baseline_id)
                if not record or record["tenant_id"] != payload.get("tenant_id"):
                    self._send_json(403, {"detail": "Baseline not found for tenant"})
                    return
                observed = payload["object"]["sha256"]
                expected = record["sha256"]
                verdict = "intact" if observed == expected else "altered"
                self._send_json(
                    200,
                    {
                        "contract_version": "0.1.0",
                        "verification_id": f"ver_{baseline_id}",
                        "baseline_id": baseline_id,
                        "verdict": verdict,
                        "expected_sha256": expected,
                        "observed_sha256": observed,
                    },
                )
                return

            self._send_json(404, {"detail": "Not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), IVSHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", state


def _unused_local_url() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def test_upload_registers_baseline_and_verify_returns_intact_then_altered(
    api, db_conn, monkeypatch
):
    server, base_url, _ = _start_ivs_http_server()
    try:
        monkeypatch.setenv("INTEGRITY_ENABLED", "true")
        monkeypatch.setenv("INTEGRITY_API_BASE_URL", base_url)

        headers = api.user_headers("tenant_a")
        up = api.upload(headers, "ehr.json", b'{"patient":"P001","bp":"120/80"}')
        assert up.status_code == 200, up.text
        body = up.json()
        transfer_id = body["transfer_id"]
        assert body["integrity_status"] == "registered"
        assert body["integrity_baseline_id"].startswith("bl_")

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT file_path, integrity_baseline_id, integrity_status FROM transfers WHERE id = %s::uuid",
                (transfer_id,),
            )
            row = cur.fetchone()
        assert row["integrity_baseline_id"].startswith("bl_")
        assert row["integrity_status"] == "registered"

        # Untouched file -> intact
        ok_check = api.client.post(
            f"/api/v1/app/doc/{transfer_id}/verify-integrity",
            headers=headers,
        )
        assert ok_check.status_code == 200, ok_check.text
        assert ok_check.json()["verdict"] == "intact"

        # Tamper 1 byte on disk -> altered
        stored = Path(row["file_path"])
        raw = bytearray(stored.read_bytes())
        raw[0] ^= 0xFF
        stored.write_bytes(bytes(raw))

        tampered_check = api.client.post(
            f"/api/v1/app/doc/{transfer_id}/verify-integrity",
            headers=headers,
        )
        assert tampered_check.status_code == 200, tampered_check.text
        assert tampered_check.json()["verdict"] == "altered"
    finally:
        server.shutdown()
        server.server_close()


def test_verify_integrity_cross_tenant_returns_404(api, monkeypatch):
    server, base_url, _ = _start_ivs_http_server()
    try:
        monkeypatch.setenv("INTEGRITY_ENABLED", "true")
        monkeypatch.setenv("INTEGRITY_API_BASE_URL", base_url)

        owner_a = api.user_headers("tenant_a")
        up = api.upload(owner_a, "secret-a.pdf", b"confidential-a")
        transfer_id = up.json()["transfer_id"]

        attacker_b = api.user_headers("tenant_b")
        resp = api.client.post(
            f"/api/v1/app/doc/{transfer_id}/verify-integrity",
            headers=attacker_b,
        )
        assert resp.status_code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_upload_with_ivs_down_returns_200_under_6s_and_audits_degraded(
    api, db_conn, monkeypatch
):
    monkeypatch.setenv("INTEGRITY_ENABLED", "true")
    monkeypatch.setenv("INTEGRITY_API_BASE_URL", _unused_local_url())

    headers = api.user_headers("tenant_a")
    t0 = time.monotonic()
    up = api.upload(headers, "offline-ivs.pdf", b"still-saved")
    elapsed = time.monotonic() - t0

    assert up.status_code == 200, up.text
    assert elapsed < 6.0
    body = up.json()
    assert body["integrity_status"] == "degraded"
    assert body["integrity_baseline_id"] is None

    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT action, details FROM audit_logs WHERE tenant_id = 'tenant_a' AND action = 'INTEGRITY_BASELINE_DEGRADED'"
        )
        audit = cur.fetchone()
    assert audit is not None
    assert body["transfer_id"] in audit["details"]


def test_ivs_require_token_valid_registers_and_wrong_token_degrades(api, monkeypatch):
    server, base_url, _ = _start_ivs_http_server(
        require_token=True, expected_token="expected-shared-secret"
    )
    try:
        monkeypatch.setenv("INTEGRITY_ENABLED", "true")
        monkeypatch.setenv("INTEGRITY_API_BASE_URL", base_url)
        headers = api.user_headers("tenant_a")

        # 1) Right token -> registered
        monkeypatch.setenv("INTEGRITY_SHARED_TOKEN", "expected-shared-secret")
        ok_up = api.upload(headers, "auth-ok.pdf", b"valid-token-bytes")
        assert ok_up.status_code == 200
        assert ok_up.json()["integrity_status"] == "registered"
        assert ok_up.json()["integrity_baseline_id"].startswith("bl_")

        # 2) Wrong token -> degraded, never 500
        monkeypatch.setenv("INTEGRITY_SHARED_TOKEN", "wrong-token")
        bad_up = api.upload(headers, "auth-bad.pdf", b"wrong-token-bytes")
        assert bad_up.status_code == 200
        assert bad_up.json()["integrity_status"] == "degraded"
        assert bad_up.json()["integrity_baseline_id"] is None
    finally:
        server.shutdown()
        server.server_close()


def test_saas_never_imports_from_api_package():
    saas_root = Path(__file__).resolve().parents[3]
    offenders = []
    for py_file in saas_root.rglob("*.py"):
        if ".venv" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(("from api.", "import api.", "from api ", "import api")):
                offenders.append(f"{py_file}:{lineno}: {stripped}")
    assert offenders == [], f"Forbidden imports from api/ found in saas/: {offenders}"