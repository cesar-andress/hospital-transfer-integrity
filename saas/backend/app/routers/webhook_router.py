import os
import re
import secrets
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app import database
from app.database import get_db, log_audit

router = APIRouter(prefix="/api/v1/webhooks", tags=["Webhooks & Activation"])

SMTP_HOST = os.getenv("SMTP_HOST", "mailhog")
SMTP_PORT = int(os.getenv("SMTP_PORT", "1025"))
FROM_EMAIL = "no-reply@saas-eu-transfer.local"
FRONTEND_TRANSFER_URL = os.getenv("FRONTEND_TRANSFER_URL", "http://app.saas.local")


class ResendActivationRequest(BaseModel):
    email: str


def send_activation_email(
    recipient_email: str,
    tenant_id: str,
    company_name: str,
    temp_password: str,
    is_upgrade: bool = False,
    new_limit: int = 100,
    new_max_accounts: int = 10,
    delta_quota: int = 100,
    delta_users: int = 10,
):
    """Send access credentials or modular upgrade confirmation via MailHog."""
    msg = MIMEMultipart("alternative")
    msg["Subject"] = (
        f"Ampliación de plan confirmada: {company_name}"
        if is_upgrade
        else f"Activación de tu espacio seguro: {company_name}"
    )
    msg["From"] = FROM_EMAIL
    msg["To"] = recipient_email

    query_params = urlencode({
        "tenant_id": tenant_id,
        "email": recipient_email,
        "password": temp_password
    })
    direct_login_url = f"{FRONTEND_TRANSFER_URL}/login?{query_params}"

    if is_upgrade:
        parts = []
        if delta_quota > 0:
            parts.append(f"<strong>+{delta_quota} envíos</strong>")
        if delta_users > 0:
            parts.append(f"<strong>+{delta_users} usuarios</strong>")
        delta_desc = " y ".join(parts) if parts else "tu ampliación"
        intro_text = (
            f"Se han añadido {delta_desc} a la organización <strong>{company_name}</strong>. "
            f"Tus nuevos límites totales son <strong>{new_limit} transferencias</strong> y "
            f"<strong>{new_max_accounts} cuentas de usuario</strong>."
        )
    else:
        intro_text = (
            f"Tu suscripción para <strong>{company_name}</strong> ha sido activada con "
            f"<strong>{new_limit} transferencias</strong> y <strong>{new_max_accounts} cuentas de usuario</strong>. "
            f"Tu infraestructura aislada en Europa ya está lista."
        )

    html_body = f"""
    <html>
      <body style="font-family: Arial, sans-serif; color: #111827;">
        <h2>{'¡Plan Ampliado en EU Secure Transfer!' if is_upgrade else '¡Bienvenido a EU Secure Transfer!'}</h2>
        <p>{intro_text}</p>
        <ul>
          <li><strong>Tenant ID:</strong> <code>{tenant_id}</code></li>
          <li><strong>Email:</strong> <code>{recipient_email}</code></li>
          <li><strong>Contraseña:</strong> <code>{temp_password}</code></li>
          <li><strong>Cuota de envíos:</strong> {new_limit}</li>
          <li><strong>Límite de usuarios:</strong> {new_max_accounts}</li>
        </ul>
        <p>
          <a href="{direct_login_url}" style="background-color: #0d9488; color: white; padding: 12px 20px; text-decoration: none; border-radius: 8px; display: inline-block; font-weight: bold;">
            Acceder Directamente a mi Cuenta
          </a>
        </p>
      </body>
    </html>
    """
    msg.attach(MIMEText(html_body, "html"))
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
            server.sendmail(FROM_EMAIL, recipient_email, msg.as_string())
    except Exception as e:
        print(f"Error enviando email de activación: {e}")


@router.get("/check-company")
def check_company_exists(cif_nif: str = "", email: str = "", conn=Depends(get_db)):
    cif_clean = cif_nif.strip().upper()
    email_clean = email.strip().lower()

    if not cif_clean and not email_clean:
        return {"exists": False}

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT tenant_id, name, cif_nif, email, quota_limit, max_accounts
            FROM tenants
            WHERE (cif_nif IS NOT NULL AND cif_nif != '' AND UPPER(cif_nif) = %s)
               OR LOWER(email) = %s
            LIMIT 1
            """,
            (cif_clean, email_clean)
        )
        tenant = cur.fetchone()

    if tenant:
        return {
            "exists": True,
            "tenant_id": tenant["tenant_id"],
            "name": tenant["name"],
            "cif_nif": tenant["cif_nif"],
            "quota_limit": tenant["quota_limit"],
            "max_accounts": tenant["max_accounts"],
        }
    return {"exists": False}


def _extract_cif_from_payload(payload: dict, billing: dict) -> str:
    if billing.get("cif_nif"):
        return str(billing["cif_nif"]).strip().upper()

    for meta in payload.get("meta_data", []):
        if meta.get("key") in ("_billing_cif_nif", "billing_cif_nif"):
            return str(meta.get("value", "")).strip().upper()
    return ""


def _extract_plan_deltas(payload: dict) -> tuple[int, int]:
    saas_delta = payload.get("saas_delta")
    if isinstance(saas_delta, dict) and ("quota" in saas_delta or "users" in saas_delta):
        return max(0, int(saas_delta.get("quota", 0))), max(0, int(saas_delta.get("users", 0)))

    line_items = payload.get("line_items")
    if isinstance(line_items, list) and len(line_items) > 0:
        total_quota = 0
        total_users = 0
        for item in line_items:
            qty = max(1, int(item.get("quantity", 1)))
            if "quota" in item or "users" in item:
                total_quota += max(0, int(item.get("quota", 0)))
                total_users += max(0, int(item.get("users", 0)))
            else:
                sku = str(item.get("sku", "")).strip().upper()
                if sku == "ADDON-QUOTA":
                    total_quota += 500 * qty
                elif sku == "ADDON-USERS":
                    total_users += 15 * qty
                else:
                    total_quota += 100 * qty
                    total_users += 10 * qty
        return total_quota, total_users

    # Fallback para payloads antiguos/tests sin line_items
    return 100, 10


@router.post("/woocommerce", status_code=status.HTTP_200_OK)
async def woocommerce_order_webhook(request: Request, conn=Depends(get_db)):
    try:
        payload = await request.json()
    except Exception:
        return {"status": "OK", "message": "Webhook ping recibido correctamente"}

    client_ip = request.client.host if request.client else None
    billing = payload.get("billing", {})
    email_raw = billing.get("email")
    if not email_raw:
        return {"status": "OK", "message": "Webhook ping recibido correctamente"}

    email_clean = email_raw.strip()
    cif_clean = _extract_cif_from_payload(payload, billing)
    company_name = billing.get("company") or f"{billing.get('first_name', 'Empresa')} {billing.get('last_name', '')}".strip()
    delta_quota, delta_users = _extract_plan_deltas(payload)

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.tenant_id, t.name, t.quota_limit, t.max_accounts, u.email AS user_email, u.password
                FROM tenants t
                JOIN users u ON u.tenant_id = t.tenant_id
                WHERE (t.cif_nif IS NOT NULL AND t.cif_nif != '' AND UPPER(t.cif_nif) = %s)
                   OR LOWER(u.email) = LOWER(%s)
                ORDER BY u.id ASC
                LIMIT 1
                """,
                (cif_clean, email_clean)
            )
            existing = cur.fetchone()

            if existing:
                new_limit = existing["quota_limit"] + delta_quota
                new_max_accounts = existing["max_accounts"] + delta_users
                cur.execute(
                    "UPDATE tenants SET quota_limit = %s, max_accounts = %s WHERE tenant_id = %s",
                    (new_limit, new_max_accounts, existing["tenant_id"])
                )
                conn.commit()
                send_activation_email(
                    email_clean,
                    existing["tenant_id"],
                    existing["name"],
                    existing["password"],
                    is_upgrade=True,
                    new_limit=new_limit,
                    new_max_accounts=new_max_accounts,
                    delta_quota=delta_quota,
                    delta_users=delta_users,
                )
                log_audit(
                    conn,
                    existing["tenant_id"],
                    email_clean,
                    "WOOCOMMERCE_UPGRADE",
                    existing["tenant_id"],
                    client_ip,
                    f"Ampliación (+{delta_quota} envíos, +{delta_users} usuarios) para CIF {cif_clean or 'N/A'}. Totales: {new_limit} envíos / {new_max_accounts} usuarios",
                )
                return {
                    "status": "OK",
                    "tenant_id": existing["tenant_id"],
                    "quota_limit": new_limit,
                    "max_accounts": new_max_accounts,
                    "message": "Plan ampliado correctamente.",
                }

            # Para un alta nueva, debe incluir obligatoriamente el Plan Inicial (cuota + usuarios)
            line_items = payload.get("line_items") or []
            explicitly_lacks_base = (
                payload.get("has_base_plan") is False
                or (
                    len(line_items) > 0
                    and not any(
                        item.get("plan_type") == "base" or str(item.get("sku", "")).upper() == "PLAN-BASE"
                        for item in line_items
                    )
                )
            )
            if delta_quota <= 0 or delta_users <= 0 or explicitly_lacks_base:
                log_audit(
                    conn,
                    "system",
                    email_clean,
                    "WOOCOMMERCE_REJECTED_NO_BASE_PLAN",
                    cif_clean or email_clean,
                    client_ip,
                    f"Intento de compra de ampliación sin cuenta previa ni Plan Inicial (CIF: {cif_clean}, email: {email_clean})",
                )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="No existe ninguna cuenta asociada a este CIF/NIF o correo. Debes contratar primero el Plan Inicial antes de adquirir ampliaciones de cuota o usuarios.",
                )

            # 2. Alta nueva de organización, su fila autoritativa en vms y su primer usuario owner
            raw_slug = re.sub(r"[^a-zA-Z0-9]", "_", company_name.lower()).strip("_")
            tenant_id = f"tenant_{raw_slug[:20]}_{secrets.token_hex(2)}"
            temp_password = secrets.token_urlsafe(8)
            base_storage = os.getenv("STORAGE_BASE_PATH") or database.STORAGE_BASE_PATH
            vm_path = os.path.join(base_storage, tenant_id)

            cur.execute(
                """
                INSERT INTO tenants (tenant_id, name, cif_nif, email, max_accounts, quota_limit, vm_storage_path)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (tenant_id, company_name, cif_clean or None, email_clean, delta_users, delta_quota, vm_path)
            )
            cur.execute(
                """
                INSERT INTO vms (tenant_id, kind, storage_root, status)
                VALUES (%s, 'fs', %s, 'active')
                ON CONFLICT (tenant_id) DO UPDATE SET storage_root = EXCLUDED.storage_root
                """,
                (tenant_id, vm_path)
            )
            cur.execute(
                """
                INSERT INTO users (tenant_id, email, password, name, role)
                VALUES (%s, %s, %s, %s, 'owner')
                """,
                (tenant_id, email_clean, temp_password, company_name)
            )
        os.makedirs(vm_path, exist_ok=True)
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Error procesando pedido de WooCommerce: {e}")

    send_activation_email(
        email_clean,
        tenant_id,
        company_name,
        temp_password,
        is_upgrade=False,
        new_limit=delta_quota,
        new_max_accounts=delta_users,
        delta_quota=delta_quota,
        delta_users=delta_users,
    )
    log_audit(
        conn,
        tenant_id,
        email_clean,
        "WOOCOMMERCE_PROVISION",
        vm_path,
        client_ip,
        f"Alta automática tras pago (CIF: {cif_clean}, {delta_quota} envíos, {delta_users} usuarios): {company_name}",
    )
    return {
        "status": "OK",
        "tenant_id": tenant_id,
        "quota_limit": delta_quota,
        "max_accounts": delta_users,
        "message": "Tenant creado y email de activación enviado.",
    }


@router.post("/resend-activation")
def resend_activation_email(body: ResendActivationRequest, request: Request, conn=Depends(get_db)):
    """Permite reenviar el email de activación desde WordPress por UX."""
    client_ip = request.client.host if request.client else None

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT u.tenant_id, u.email, u.password, t.name, t.quota_limit, t.max_accounts
            FROM users u
            JOIN tenants t ON u.tenant_id = t.tenant_id
            WHERE LOWER(u.email) = LOWER(%s)
            LIMIT 1
            """,
            (body.email.strip(),)
        )
        user = cur.fetchone()

    if not user:
        raise HTTPException(status_code=404, detail="No existe ninguna suscripción activa con ese email.")

    send_activation_email(
        user["email"],
        user["tenant_id"],
        user["name"],
        user["password"],
        new_limit=user["quota_limit"],
        new_max_accounts=user["max_accounts"],
    )
    log_audit(conn, user["tenant_id"], user["email"], "RESEND_ACTIVATION", user["tenant_id"], client_ip, "Reenvío de email de activación")

    return {"status": "OK", "message": f"Email de activación reenviado a {user['email']}."}