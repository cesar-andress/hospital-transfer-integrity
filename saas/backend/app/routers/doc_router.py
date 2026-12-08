"""Tenant workspace: upload, list, delete transfers, integrity checks, and public OTP download."""

import ntpath
import os
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app import database
from app.auth.middleware import get_current_tenant_user
from app.database import get_db, log_audit
from app.email_utils import send_transfer_email
from app.integrity_client import (
    register_baseline_for_file,
    verify_file_against_baseline,
)
from app.metrics.prometheus import TENANT_QUOTA_REMAINING, TENANT_REQUESTS

router = APIRouter(prefix="/api/v1/app", tags=["Documents & Transfers"])

FRONTEND_TRANSFER_URL = os.getenv("FRONTEND_TRANSFER_URL", "http://app.saas.local")


class OTPVerifyRequest(BaseModel):
    otp_code: str


def assert_under_root(root: str, path: str) -> str:
    """Resolve symlinks and verify ``path`` sits strictly inside ``root``."""
    real_root = os.path.realpath(os.fspath(root))
    real_target = os.path.realpath(os.fspath(path))
    try:
        common = os.path.commonpath([real_root, real_target])
    except ValueError as exc:
        raise ValueError(f"Path '{path}' is on a different drive than '{root}'") from exc
    if common != real_root or real_target == real_root:
        raise ValueError(f"Path '{path}' escapes storage root '{root}'")
    return real_target


def safe_join(root: str, name: str) -> str:
    """Join a single untrusted filename onto ``root`` without allowing traversal."""
    if not isinstance(name, str) or not name or not name.strip():
        raise ValueError("Filename cannot be empty")
    if "\x00" in name or len(name.encode("utf-8")) > 255:
        raise ValueError("Invalid filename length or null byte")
    if (
        os.path.isabs(name)
        or name.startswith(("/", "\\"))
        or ntpath.splitdrive(name)[0]
        or "/" in name
        or "\\" in name
        or name in (".", "..")
    ):
        raise ValueError(f"Unsafe filename '{name}'")
    return assert_under_root(root, os.path.join(os.fspath(root), name))


def _get_storage_base_path() -> str:
    """Return active storage base path honoring runtime test environment overrides."""
    return os.getenv("STORAGE_BASE_PATH") or database.STORAGE_BASE_PATH


def _resolve_tenant_root(tenant_id: str, raw_vm_path: Optional[str]) -> str:
    """Return validated tenant VM root strictly inside STORAGE_BASE_PATH."""
    base_path = _get_storage_base_path()
    candidate = raw_vm_path or os.path.join(base_path, tenant_id)
    try:
        return assert_under_root(base_path, candidate)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid tenant storage root configuration: {exc}",
        ) from exc


@router.get("/doc")
def get_documents(
    current_user: dict = Depends(get_current_tenant_user),
    conn=Depends(get_db),
):
    """List transfers for the caller's tenant and update quota metrics."""
    tenant_id = current_user.get("tenant_id")
    user_email = current_user.get("sub")

    with conn.cursor() as cur:
        cur.execute("SELECT quota_limit FROM tenants WHERE tenant_id = %s", (tenant_id,))
        tenant = cur.fetchone()
        quota_limit = tenant["quota_limit"] if tenant else current_user.get("quota_limit", 100)

        cur.execute(
            """
            SELECT id::text, tenant_id, sender_email AS sender, recipient_email AS recipient,
                   file_name AS title, file_size_bytes, otp_verified,
                   integrity_baseline_id, integrity_status, expires_at, created_at
            FROM transfers
            WHERE tenant_id = %s
            ORDER BY created_at DESC
            """,
            (tenant_id,),
        )
        tenant_docs = cur.fetchall()

    used_quota = len(tenant_docs)
    quota_remaining = max(0, quota_limit - used_quota)

    TENANT_REQUESTS.labels(tenant_id=tenant_id, endpoint="/app/doc", status_code="200").inc()
    TENANT_QUOTA_REMAINING.labels(tenant_id=tenant_id).set(quota_remaining)

    return {
        "tenant_id": tenant_id,
        "current_user": user_email,
        "quota_remaining": quota_remaining,
        "documents": tenant_docs,
    }


@router.post("/doc")
async def upload_and_send_file(
    request: Request,
    file: UploadFile = File(...),
    recipient: Optional[str] = Form(None),
    title: Optional[str] = Form(None),
    current_user: dict = Depends(get_current_tenant_user),
    conn=Depends(get_db),
):
    """
    Store a file under the tenant VM path, register an IVS baseline (soft-failing
    to 'degraded' if IVS is unreachable), and optionally email an OTP download link.
    """
    tenant_id = current_user.get("tenant_id")
    sender_email = current_user.get("sub")
    client_ip = request.client.host if request.client else None

    with conn.cursor() as cur:
        cur.execute(
            "SELECT quota_limit, vm_storage_path FROM tenants WHERE tenant_id = %s",
            (tenant_id,),
        )
        tenant = cur.fetchone()
        if not tenant:
            raise HTTPException(status_code=404, detail="Tenant not found")

        quota_limit = tenant["quota_limit"]
        vm_path = _resolve_tenant_root(tenant_id, tenant["vm_storage_path"])

        cur.execute(
            "SELECT COUNT(*)::int AS total FROM transfers WHERE tenant_id = %s",
            (tenant_id,),
        )
        used_quota = cur.fetchone()["total"]

    if used_quota >= quota_limit:
        TENANT_REQUESTS.labels(tenant_id=tenant_id, endpoint="/app/doc", status_code="429").inc()
        TENANT_QUOTA_REMAINING.labels(tenant_id=tenant_id).set(0)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Quota exceeded for tenant '{tenant_id}'. Max: {quota_limit}.",
        )

    raw_name = title.strip() if title and title.strip() else (file.filename or "")
    transfer_id = str(uuid.uuid4())
    try:
        safe_join(vm_path, raw_name)
        safe_filename = raw_name
        stored_filename = f"{transfer_id}_{safe_filename}"
        file_path = safe_join(vm_path, stored_filename)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid filename or title: {exc}",
        ) from exc

    os.makedirs(vm_path, exist_ok=True)
    file_bytes = await file.read()
    with open(file_path, "wb") as out:
        out.write(file_bytes)

    file_size = len(file_bytes)
    recipient_val = recipient.strip() if recipient and recipient.strip() else None
    otp_code = f"{secrets.randbelow(1000000):06d}" if recipient_val else None
    expires_at = datetime.utcnow() + timedelta(hours=24)

    integrity = register_baseline_for_file(
        tenant_id=tenant_id,
        transfer_id=transfer_id,
        filename=safe_filename,
        content=file_bytes,
        media_type=file.content_type or "application/octet-stream",
    )
    baseline_id = integrity.get("baseline_id")
    integrity_status = integrity.get("status", "degraded")

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO transfers
                (id, tenant_id, sender_email, recipient_email, file_name,
                 file_path, file_size_bytes, otp_code, integrity_baseline_id,
                 integrity_status, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                transfer_id,
                tenant_id,
                sender_email,
                recipient_val,
                safe_filename,
                file_path,
                file_size,
                otp_code,
                baseline_id,
                integrity_status,
                expires_at,
            ),
        )
    conn.commit()

    if integrity_status == "degraded":
        reason = integrity.get("reason", "IVS unavailable")
        log_audit(
            conn,
            tenant_id,
            sender_email,
            "INTEGRITY_BASELINE_DEGRADED",
            safe_filename,
            client_ip,
            f"transfer={transfer_id} reason={reason}",
        )
    elif integrity_status == "registered":
        log_audit(
            conn,
            tenant_id,
            sender_email,
            "INTEGRITY_BASELINE",
            safe_filename,
            client_ip,
            f"baseline={baseline_id} status={integrity_status}",
        )

    download_url = f"{FRONTEND_TRANSFER_URL}/download/{transfer_id}"
    if recipient_val:
        send_transfer_email(
            recipient_val, sender_email, safe_filename, download_url, otp_code
        )
        log_audit(
            conn,
            tenant_id,
            sender_email,
            "SEND_LINK",
            safe_filename,
            client_ip,
            f"Sent to {recipient_val} (ID: {transfer_id})",
        )
        msg_out = f"File '{safe_filename}' uploaded and sent to {recipient_val}."
    else:
        log_audit(
            conn,
            tenant_id,
            sender_email,
            "UPLOAD_PERSONAL",
            safe_filename,
            client_ip,
            f"Stored on tenant VM (ID: {transfer_id})",
        )
        msg_out = f"File '{safe_filename}' saved to personal workspace."

    TENANT_REQUESTS.labels(tenant_id=tenant_id, endpoint="/app/doc", status_code="201").inc()
    TENANT_QUOTA_REMAINING.labels(tenant_id=tenant_id).set(
        max(0, quota_limit - used_quota - 1)
    )

    return {
        "status": "OK",
        "transfer_id": transfer_id,
        "integrity_baseline_id": baseline_id,
        "integrity_status": integrity_status,
        "download_url": download_url if recipient_val else None,
        "message": msg_out,
    }


@router.post("/doc/{transfer_id}/verify-integrity")
def verify_transfer_integrity(
    transfer_id: str,
    request: Request,
    current_user: dict = Depends(get_current_tenant_user),
    conn=Depends(get_db),
):
    """Recompute SHA-256 on the owning tenant's stored file and verify against the IVS baseline."""
    tenant_id = current_user.get("tenant_id")
    user_email = current_user.get("sub")
    client_ip = request.client.host if request.client else None

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id::text, tenant_id, file_name, file_path,
                   integrity_baseline_id, integrity_status
            FROM transfers
            WHERE id = %s::uuid AND tenant_id = %s
            """,
            (transfer_id, tenant_id),
        )
        transfer = cur.fetchone()

        cur.execute(
            "SELECT vm_storage_path FROM tenants WHERE tenant_id = %s",
            (tenant_id,),
        )
        tenant = cur.fetchone()

    if not transfer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transfer not found or does not belong to this tenant.",
        )

    baseline_id = transfer["integrity_baseline_id"]
    if not baseline_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Transfer has no registered integrity baseline to verify against.",
        )

    tenant_root = _resolve_tenant_root(
        tenant_id, tenant["vm_storage_path"] if tenant else None
    )
    try:
        safe_file_path = assert_under_root(tenant_root, transfer["file_path"])
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Stored file path escapes tenant storage root.",
        ) from exc

    if not os.path.exists(safe_file_path):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Physical file no longer exists on the VM.",
        )

    with open(safe_file_path, "rb") as fh:
        current_bytes = fh.read()

    verification = verify_file_against_baseline(
        tenant_id=tenant_id,
        transfer_id=transfer_id,
        baseline_id=baseline_id,
        content=current_bytes,
    )
    verdict = verification.get("verdict", "unknown")

    log_audit(
        conn,
        tenant_id,
        user_email,
        "INTEGRITY_VERIFICATION",
        transfer["file_name"],
        client_ip,
        f"transfer={transfer_id} baseline={baseline_id} verdict={verdict}",
    )

    return {
        "status": "OK",
        "transfer_id": transfer_id,
        "integrity_baseline_id": baseline_id,
        "verdict": verdict,
        "verification": verification,
    }


@router.post("/download/{transfer_id}/verify-otp")
def verify_otp_and_download(
    transfer_id: str,
    body: OTPVerifyRequest,
    request: Request,
    conn=Depends(get_db),
):
    """Public endpoint: validate OTP and stream the file from disk."""
    client_ip = request.client.host if request.client else None

    with conn.cursor() as cur:
        cur.execute("SELECT * FROM transfers WHERE id = %s::uuid", (transfer_id,))
        transfer = cur.fetchone()

    if not transfer:
        raise HTTPException(status_code=404, detail="Transfer link not found.")

    if transfer["expires_at"] and datetime.utcnow() > transfer["expires_at"]:
        raise HTTPException(status_code=410, detail="Download link has expired.")

    if transfer["otp_code"] != body.otp_code.strip():
        log_audit(
            conn,
            transfer["tenant_id"],
            transfer["recipient_email"],
            "OTP_FAILED",
            transfer["file_name"],
            client_ip,
            f"Failed OTP for ID: {transfer_id}",
        )
        raise HTTPException(status_code=401, detail="Incorrect OTP code.")

    with conn.cursor() as cur:
        cur.execute(
            "SELECT vm_storage_path FROM tenants WHERE tenant_id = %s",
            (transfer["tenant_id"],),
        )
        tenant = cur.fetchone()

    base_path = _get_storage_base_path()
    raw_tenant_root = (
        tenant["vm_storage_path"]
        if tenant and tenant["vm_storage_path"]
        else os.path.join(base_path, transfer["tenant_id"])
    )
    try:
        tenant_root = assert_under_root(base_path, raw_tenant_root)
        safe_file_path = assert_under_root(tenant_root, transfer["file_path"])
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Stored file path escapes tenant storage root.",
        ) from exc

    if not os.path.exists(safe_file_path):
        raise HTTPException(status_code=404, detail="Physical file no longer exists on the VM.")

    with conn.cursor() as cur:
        cur.execute(
            "UPDATE transfers SET otp_verified = TRUE WHERE id = %s::uuid",
            (transfer_id,),
        )
    conn.commit()

    log_audit(
        conn,
        transfer["tenant_id"],
        transfer["recipient_email"],
        "DOWNLOAD",
        transfer["file_name"],
        client_ip,
        f"OTP-verified download (ID: {transfer_id})",
    )

    return FileResponse(
        path=safe_file_path,
        filename=transfer["file_name"],
        media_type="application/octet-stream",
    )


@router.delete("/doc/{transfer_id}")
def delete_document(
    transfer_id: str,
    request: Request,
    current_user: dict = Depends(get_current_tenant_user),
    conn=Depends(get_db),
):
    """Delete a transfer row scoped to the caller's tenant and remove the file."""
    tenant_id = current_user.get("tenant_id")
    client_ip = request.client.host if request.client else None

    with conn.cursor() as cur:
        cur.execute(
            "SELECT vm_storage_path FROM tenants WHERE tenant_id = %s",
            (tenant_id,),
        )
        tenant = cur.fetchone()

        cur.execute(
            """
            DELETE FROM transfers
            WHERE id = %s::uuid AND tenant_id = %s
            RETURNING file_name, file_path
            """,
            (transfer_id, tenant_id),
        )
        deleted = cur.fetchone()

    if not deleted:
        raise HTTPException(
            status_code=404,
            detail="Document not found or does not belong to this tenant",
        )

    tenant_root = _resolve_tenant_root(
        tenant_id, tenant["vm_storage_path"] if tenant else None
    )
    safe_file_path = None
    if deleted["file_path"]:
        try:
            safe_file_path = assert_under_root(tenant_root, deleted["file_path"])
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Stored file path escapes tenant storage root.",
            ) from exc

    conn.commit()

    if safe_file_path and os.path.exists(safe_file_path):
        os.remove(safe_file_path)

    log_audit(
        conn,
        tenant_id,
        current_user.get("sub"),
        "DELETE_FILE",
        deleted["file_name"],
        client_ip,
        f"Deleted ID: {transfer_id}",
    )

    return {
        "status": "OK",
        "message": f"File '{deleted['file_name']}' deleted successfully.",
    }