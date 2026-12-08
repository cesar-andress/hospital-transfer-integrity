"""HTTP client for Alessa's Integrity Verification Service (IVS).

When INTEGRITY_ENABLED is false or the remote call fails, callers soft-fail:
the transfer SaaS must keep working. Standalone compose defaults to the local
echo stub (http://integrity-stub:8090); joint compose points to http://api:8090.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

CONTRACT_VERSION = "0.1.0"
REQUEST_TIMEOUT_SECONDS = 3.0


def _enabled() -> bool:
    return os.getenv("INTEGRITY_ENABLED", "true").lower() in {"1", "true", "yes"}


def _base_url() -> str:
    return os.getenv("INTEGRITY_API_BASE_URL", "http://integrity-stub:8090").rstrip("/")


def _token() -> Optional[str]:
    return os.getenv("INTEGRITY_SHARED_TOKEN") or None


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"{_base_url()}{path}"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = _token()
    if token:
        headers["X-Integrity-Token"] = token
    body = json.dumps(payload).encode("utf-8")
    req = Request(url, data=body, headers=headers, method="POST")
    with urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
        return json.loads(resp.read().decode("utf-8"))


def register_baseline_for_file(
    *,
    tenant_id: str,
    transfer_id: str,
    filename: str,
    content: bytes,
    media_type: str = "application/octet-stream",
) -> dict[str, Any]:
    """Best-effort baseline registration after a successful upload."""
    if not _enabled():
        return {
            "status": "disabled",
            "baseline_id": None,
            "contract_version": CONTRACT_VERSION,
        }
    payload = {
        "contract_version": CONTRACT_VERSION,
        "tenant_id": tenant_id,
        "object": {
            "kind": "file",
            "transfer_id": transfer_id,
            "filename": filename,
            "media_type": media_type,
            "size_bytes": len(content),
            "sha256": sha256_hex(content),
        },
        "context": {"source": "mvp-saas-upload", "case": "file"},
    }
    try:
        res = _post("/v1/baselines", payload)
        baseline_id = res.get("baseline_id")
        if not baseline_id:
            return {
                "status": "degraded",
                "baseline_id": None,
                "reason": "IVS response missing baseline_id",
                "contract_version": CONTRACT_VERSION,
            }
        return {
            "status": "registered",
            "baseline_id": baseline_id,
            "contract_version": res.get("contract_version", CONTRACT_VERSION),
        }
    except (URLError, HTTPError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return {
            "status": "degraded",
            "baseline_id": None,
            "reason": str(exc),
            "contract_version": CONTRACT_VERSION,
        }


def verify_file_against_baseline(
    *,
    tenant_id: str,
    transfer_id: str,
    baseline_id: Optional[str],
    content: bytes,
    reason: str = "on_demand_check",
) -> dict[str, Any]:
    """Verify current file bytes on disk against the stored IVS baseline."""
    if not _enabled():
        return {"verdict": "disabled", "contract_version": CONTRACT_VERSION}
    payload = {
        "contract_version": CONTRACT_VERSION,
        "tenant_id": tenant_id,
        "baseline_id": baseline_id,
        "object": {
            "kind": "file",
            "transfer_id": transfer_id,
            "sha256": sha256_hex(content),
        },
        "context": {"reason": reason},
    }
    try:
        return _post("/v1/verifications", payload)
    except (URLError, HTTPError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return {
            "verdict": "degraded",
            "reason": str(exc),
            "contract_version": CONTRACT_VERSION,
        }