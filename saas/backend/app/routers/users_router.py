"""Tenant team management: list and invite colleagues under max_accounts."""

import re
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app.auth.middleware import get_current_tenant_user
from app.database import get_db, log_audit

router = APIRouter(prefix="/api/v1/app", tags=["Tenant Users"])

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class TenantUserCreateRequest(BaseModel):
    email: str
    name: Optional[str] = None
    password: Optional[str] = None


def create_user_for_tenant(
    conn,
    *,
    tenant_id: str,
    email: str,
    name: Optional[str] = None,
    password: Optional[str] = None,
    role: str = "user",
) -> dict:
    """
    Insert a user into ``tenant_id`` enforcing ``tenants.max_accounts``.

    Locks the tenant row with ``FOR UPDATE`` so concurrent invitations cannot
    overshoot ``max_accounts``.
    """
    clean_email = email.strip().lower()
    if not EMAIL_REGEX.match(clean_email):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid email format.",
        )

    clean_name = (name or clean_email.split("@")[0]).strip()
    effective_password = (
        password if password and password.strip() else secrets.token_urlsafe(10)
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT tenant_id, max_accounts, is_active
            FROM tenants
            WHERE tenant_id = %s
            FOR UPDATE
            """,
            (tenant_id,),
        )
        tenant = cur.fetchone()
        if not tenant:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Tenant '{tenant_id}' not found",
            )
        if not tenant["is_active"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tenant is deactivated",
            )

        cur.execute(
            "SELECT COUNT(*)::int AS total FROM users WHERE tenant_id = %s",
            (tenant_id,),
        )
        current_count = cur.fetchone()["total"]

        if current_count >= tenant["max_accounts"]:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Maximum number of accounts ({tenant['max_accounts']}) "
                    f"reached for tenant '{tenant_id}'."
                ),
            )

        cur.execute(
            "SELECT 1 FROM users WHERE tenant_id = %s AND LOWER(email) = %s",
            (tenant_id, clean_email),
        )
        if cur.fetchone():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"User '{clean_email}' already belongs to tenant '{tenant_id}'.",
            )

        cur.execute(
            """
            INSERT INTO users (tenant_id, email, password, name, role)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, tenant_id, email, name, role
            """,
            (tenant_id, clean_email, effective_password, clean_name, role),
        )
        created = dict(cur.fetchone())

    created["generated_password"] = (
        None if (password and password.strip()) else effective_password
    )
    return created


@router.get("/users")
def list_tenant_users(
    current_user: dict = Depends(get_current_tenant_user),
    conn=Depends(get_db),
):
    """List all users belonging to the caller's tenant and account capacity."""
    tenant_id = current_user.get("tenant_id")
    if current_user.get("role") == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Use /api/v1/admin/tenants/{tenant_id}/users for admin queries",
        )

    with conn.cursor() as cur:
        cur.execute(
            "SELECT max_accounts FROM tenants WHERE tenant_id = %s",
            (tenant_id,),
        )
        tenant = cur.fetchone()
        if not tenant:
            raise HTTPException(status_code=404, detail="Tenant not found")

        cur.execute(
            """
            SELECT id, tenant_id, email, name, role
            FROM users
            WHERE tenant_id = %s
            ORDER BY id ASC
            """,
            (tenant_id,),
        )
        users = cur.fetchall()

    return {
        "tenant_id": tenant_id,
        "used_accounts": len(users),
        "max_accounts": tenant["max_accounts"],
        "users": users,
    }


@router.post("/users", status_code=status.HTTP_201_CREATED)
def invite_tenant_user(
    payload: TenantUserCreateRequest,
    request: Request,
    current_user: dict = Depends(get_current_tenant_user),
    conn=Depends(get_db),
):
    """Invite a colleague into the caller's tenant VM (owner role required, within max_accounts)."""
    tenant_id = current_user.get("tenant_id")
    caller_email = current_user.get("sub")
    if current_user.get("role") == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Use /api/v1/admin/tenants/{tenant_id}/users for admin user creation",
        )

    with conn.cursor() as cur:
        cur.execute(
            "SELECT role FROM users WHERE tenant_id = %s AND LOWER(email) = LOWER(%s)",
            (tenant_id, caller_email),
        )
        caller_row = cur.fetchone()

    if not caller_row or caller_row["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the tenant owner can invite new users.",
        )

    try:
        created = create_user_for_tenant(
            conn,
            tenant_id=tenant_id,
            email=payload.email,
            name=payload.name,
            password=payload.password,
            role="user",
        )
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    except Exception as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error inviting user: {exc}",
        )

    client_ip = request.client.host if request.client else None
    log_audit(
        conn,
        tenant_id,
        caller_email,
        "USER_INVITED",
        created["email"],
        client_ip,
        f"Invited colleague '{created['email']}' into tenant '{tenant_id}'",
    )

    return {
        "status": "OK",
        "message": f"User '{created['email']}' added to tenant '{tenant_id}'.",
        "user": created,
    }