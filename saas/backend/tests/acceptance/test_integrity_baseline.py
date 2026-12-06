"""Spec: IVS baseline persistence and on-demand file integrity verification (D2)."""

import hashlib

import pytest

from app import integrity_client


@pytest.fixture
def fake_ivs(monkeypatch):
    """In-memory mock of Alessa's IVS endpoints (/v1/baselines and /v1/verifications)."""
    state = {"baselines": {}, "calls": [], "fail_baselines": False}

    def fake_post(path, payload):
        state["calls"].append((path, payload))
        if path == "/v1/baselines":
            if state["fail_baselines"]:
                raise OSError("connection refused")
            transfer_id = payload["object"]["transfer_id"]
            baseline_id = f"bl_{transfer_id[:8]}"
            state["baselines"][baseline_id] = {
                "tenant_id": payload["tenant_id"],
                "sha256": payload["object"]["sha256"],
            }
            return {
                "contract_version": "0.1.0",
                "baseline_id": baseline_id,
                "status": "registered",
                "algorithm": "sha256+ed25519",
                "registered_at": "2026-12-06T10:00:00Z",
            }
        if path == "/v1/verifications":
            baseline_id = payload["baseline_id"]
            stored = state["baselines"].get(baseline_id)
            if not stored:
                verdict = "unknown"
                hash_match = False
            elif stored["sha256"] == payload["object"]["sha256"]:
                verdict = "intact"
                hash_match = True
            else:
                verdict = "altered"
                hash_match = False
            return {
                "contract_version": "0.1.0",
                "verification_id": f"vr_{baseline_id[3:]}",
                "baseline_id": baseline_id,
                "verdict": verdict,
                "detail": {"hash_match": hash_match, "signature_valid": True, "notes": []},
                "checked_at": "2026-12-06T11:00:00Z",
            }
        raise AssertionError(f"Unexpected IVS path: {path}")

    monkeypatch.setattr(integrity_client, "_post", fake_post)
    return state


def test_upload_persists_baseline_id_and_exposes_it_in_listing(api, db_conn, fake_ivs):
    headers = api.user_headers("tenant_a")
    resp = api.upload(headers, "historia.pdf", b"clinical-payload")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    transfer_id = body["transfer_id"]
    expected_baseline = f"bl_{transfer_id[:8]}"

    assert body["baseline_id"] == expected_baseline
    assert body["integrity_status"] == "registered"

    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT baseline_id, integrity_status FROM transfers WHERE id = %s::uuid",
            (transfer_id,),
        )
        row = cur.fetchone()
    assert row["baseline_id"] == expected_baseline
    assert row["integrity_status"] == "registered"

    docs = api.documents(headers)["documents"]
    assert len(docs) == 1
    assert docs[0]["baseline_id"] == expected_baseline
    assert docs[0]["integrity_status"] == "registered"


def test_upload_degrades_gracefully_when_ivs_is_unreachable(api, db_conn, fake_ivs):
    fake_ivs["fail_baselines"] = True
    headers = api.user_headers("tenant_a")
    resp = api.upload(headers, "resilient.txt", b"still-saved")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    transfer_id = body["transfer_id"]

    assert body["baseline_id"] is None
    assert body["integrity_status"] == "degraded"

    # Attempting verification without a baseline returns 409 Conflict cleanly.
    verify_resp = api.client.post(
        f"/api/v1/app/doc/{transfer_id}/verify-integrity",
        headers=headers,
    )
    assert verify_resp.status_code == 409


def test_verify_integrity_detects_intact_and_tampered_files(api, db_conn, fake_ivs):
    headers = api.user_headers("tenant_a")
    original_bytes = b"original-dicom-header"
    upload_resp = api.upload(headers, "scan.dcm", original_bytes)
    transfer_id = upload_resp.json()["transfer_id"]
    baseline_id = upload_resp.json()["baseline_id"]

    # 1. Verify untouched file -> intact
    resp_ok = api.client.post(
        f"/api/v1/app/doc/{transfer_id}/verify-integrity",
        json={"reason": "routine_check"},
        headers=headers,
    )
    assert resp_ok.status_code == 200, resp_ok.text
    data_ok = resp_ok.json()
    assert data_ok["baseline_id"] == baseline_id
    assert data_ok["verdict"] == "intact"

    # 2. Tamper file on disk (simulated ransomware / corruption) -> altered
    with db_conn.cursor() as cur:
        cur.execute("SELECT file_path FROM transfers WHERE id = %s::uuid", (transfer_id,))
        file_path = cur.fetchone()["file_path"]
    tampered_bytes = b"ENCRYPTED-BY-RANSOMWARE"
    with open(file_path, "wb") as f:
        f.write(tampered_bytes)

    resp_bad = api.client.post(
        f"/api/v1/app/doc/{transfer_id}/verify-integrity",
        json={"reason": "post_incident_check"},
        headers=headers,
    )
    assert resp_bad.status_code == 200, resp_bad.text
    assert resp_bad.json()["verdict"] == "altered"

    # Verify the SHA-256 sent to IVS matches the tampered file on disk
    last_path, last_payload = fake_ivs["calls"][-1]
    assert last_path == "/v1/verifications"
    assert last_payload["baseline_id"] == baseline_id
    assert last_payload["object"]["sha256"] == hashlib.sha256(tampered_bytes).hexdigest()

    # Check DB status and audit log trail
    with db_conn.cursor() as cur:
        cur.execute("SELECT integrity_status FROM transfers WHERE id = %s::uuid", (transfer_id,))
        assert cur.fetchone()["integrity_status"] == "altered"
        cur.execute("SELECT count(*) AS n FROM audit_logs WHERE action = 'INTEGRITY_VERIFY'")
        assert cur.fetchone()["n"] == 2


def test_other_tenant_cannot_verify_my_document_integrity(api, fake_ivs):
    owner_headers = api.user_headers("tenant_a")
    other_headers = api.user_headers("tenant_b")
    transfer_id = api.upload(owner_headers, "secret.pdf", b"alfa-only").json()["transfer_id"]

    resp = api.client.post(
        f"/api/v1/app/doc/{transfer_id}/verify-integrity",
        headers=other_headers,
    )
    assert resp.status_code == 404