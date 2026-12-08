"""Acceptance battery for the 2026-12-02 path-guards milestone."""

import hashlib
import os
from pathlib import Path

import pytest

pytestmark = [pytest.mark.acceptance, pytest.mark.db]


def _files_under(root: Path):
    if not root.exists():
        return []
    return [p for p in root.rglob("*") if p.is_file()]


def _verify(api, transfer_id, otp):
    return api.client.post(
        f"/api/v1/app/download/{transfer_id}/verify-otp",
        json={"otp_code": otp},
    )


# --------------------------------------------------------------------------- #
# Upload sanitisation
# --------------------------------------------------------------------------- #
def test_upload_rejects_traversal_title_with_client_error(api, storage_root):
    headers = api.user_headers("tenant_a")
    resp = api.upload(headers, "x.txt", b"pwn", title="../../evil.txt")
    assert resp.status_code == 400
    assert not (storage_root.parent / "evil.txt").exists()
    for stored in _files_under(storage_root / "tenant_a"):
        assert os.path.commonpath([str(storage_root / "tenant_a"), str(stored)]) == str(
            storage_root / "tenant_a"
        )


def test_upload_rejects_absolute_title(api, storage_root):
    headers = api.user_headers("tenant_a")
    before = set(_files_under(storage_root / "tenant_a"))
    resp = api.upload(headers, "x.txt", b"pwn", title="/tmp/evil.txt")
    assert resp.status_code == 400
    after = set(_files_under(storage_root / "tenant_a"))
    assert after == before


def test_upload_rejects_backslash_traversal_title(api, storage_root):
    headers = api.user_headers("tenant_a")
    resp = api.upload(headers, "x.txt", b"pwn", title=r"..\..\evil.txt")
    assert resp.status_code == 400
    assert not (storage_root.parent / "evil.txt").exists()


def test_upload_rejects_nul_byte_in_title_with_400(api):
    headers = api.user_headers("tenant_a")
    resp = api.upload(headers, "x.txt", b"pwn", title="evil\x00.txt")
    assert resp.status_code == 400


@pytest.mark.parametrize("bad_title", [".", "..", "   "])
def test_upload_rejects_dot_or_blank_title_when_filename_is_malicious(api, bad_title):
    headers = api.user_headers("tenant_a")
    resp = api.upload(headers, "../evil.txt", b"pwn", title=bad_title)
    assert resp.status_code == 400


def test_upload_rejects_name_longer_than_255_bytes_with_400(api):
    headers = api.user_headers("tenant_a")
    long_title = "a" * 256 + ".txt"
    resp = api.upload(headers, "ok.txt", b"data", title=long_title)
    assert resp.status_code == 400


def test_upload_without_title_rejects_traversal_filename(api):
    headers = api.user_headers("tenant_a")
    resp = api.upload(headers, "../x.txt", b"pwn", title=None)
    assert resp.status_code == 400


def test_upload_accepts_legitimate_spanish_filename_and_preserves_sha256(api, outbox):
    headers = api.user_headers("tenant_a")
    payload = b"contenido-clinico-sensible-12345"
    resp = api.upload(
        headers,
        "Informe clínico ñ.pdf",
        payload,
        recipient="medico@hospital.test",
        title="Informe clínico ñ.pdf",
    )
    assert resp.status_code == 200, resp.text
    transfer_id = resp.json()["transfer_id"]
    otp = outbox["transfer"][0]["otp_code"]

    dl = _verify(api, transfer_id, otp)
    assert dl.status_code == 200
    assert hashlib.sha256(dl.content).hexdigest() == hashlib.sha256(payload).hexdigest()


def test_upload_rejects_storage_path_outside_base(api, db_conn, storage_root):
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE tenants SET vm_storage_path = %s WHERE tenant_id = 'tenant_a'",
            (str(storage_root.parent / "outside"),),
        )
    resp = api.upload(api.user_headers("tenant_a"), "x.txt", b"data")
    assert resp.status_code >= 400
    assert not (storage_root.parent / "outside").exists()


# --------------------------------------------------------------------------- #
# OTP download & delete re-checks
# --------------------------------------------------------------------------- #
@pytest.fixture
def sent(api, outbox):
    content = b"path-guard-payload"
    resp = api.upload(
        api.user_headers("tenant_a"),
        "contract.pdf",
        content,
        recipient="client@ext.test",
    )
    assert resp.status_code == 200, resp.text
    mail = outbox["transfer"][0]
    return resp.json()["transfer_id"], mail["otp_code"], content


def test_otp_refuses_file_outside_tenant_root(api, sent, db_conn, tmp_path):
    transfer_id, otp, _ = sent
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("not a tenant file")
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE transfers SET file_path = %s WHERE id = %s::uuid",
            (str(secret), transfer_id),
        )
    resp = _verify(api, transfer_id, otp)
    assert resp.status_code in (403, 404)
    assert b"not a tenant file" not in resp.content


def test_otp_refuses_file_in_other_tenant_root(api, sent, db_conn, storage_root):
    transfer_id, otp, _ = sent
    foreign = storage_root / "tenant_b" / "other.txt"
    foreign.parent.mkdir(parents=True, exist_ok=True)
    foreign.write_text("tenant-b-private")
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE transfers SET file_path = %s WHERE id = %s::uuid",
            (str(foreign), transfer_id),
        )
    resp = _verify(api, transfer_id, otp)
    assert resp.status_code in (403, 404)
    assert b"tenant-b-private" not in resp.content


def test_otp_refuses_sibling_prefix_tenant_a2(api, sent, db_conn, storage_root):
    transfer_id, otp, _ = sent
    sibling = storage_root / "tenant_a2" / "secret.txt"
    sibling.parent.mkdir(parents=True, exist_ok=True)
    sibling.write_text("tenant-a2-secret")
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE transfers SET file_path = %s WHERE id = %s::uuid",
            (str(sibling), transfer_id),
        )
    resp = _verify(api, transfer_id, otp)
    assert resp.status_code in (403, 404)
    assert b"tenant-a2-secret" not in resp.content


def test_otp_refuses_symlink_escape(api, sent, db_conn, storage_root, tmp_path):
    transfer_id, otp, _ = sent
    outside = tmp_path / "linked-secret.txt"
    outside.write_text("via-symlink")
    link = storage_root / "tenant_a" / "link.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not available")
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE transfers SET file_path = %s WHERE id = %s::uuid",
            (str(link), transfer_id),
        )
    resp = _verify(api, transfer_id, otp)
    assert resp.status_code in (403, 404)
    assert b"via-symlink" not in resp.content


def test_delete_refuses_tampered_external_file_path_without_deleting_it(
    api, sent, db_conn, tmp_path
):
    transfer_id, _, _ = sent
    external = tmp_path / "do-not-delete.txt"
    external.write_text("precious-host-file")
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE transfers SET file_path = %s WHERE id = %s::uuid",
            (str(external), transfer_id),
        )

    resp = api.client.delete(
        f"/api/v1/app/doc/{transfer_id}",
        headers=api.user_headers("tenant_a"),
    )
    assert resp.status_code in (403, 404)
    assert external.exists() and external.read_text() == "precious-host-file"