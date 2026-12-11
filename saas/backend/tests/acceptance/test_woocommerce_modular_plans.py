"""Acceptance tests for WooCommerce modular subscription & add-on provisioning."""


def _wc_payload(
    *,
    email: str,
    cif: str,
    company: str,
    sku: str,
    plan_type: str,
    quota: int,
    users: int,
    has_base_plan: bool,
    quantity: int = 1,
):
    return {
        "id": 9001,
        "status": "completed",
        "total": "49.00",
        "has_base_plan": has_base_plan,
        "saas_delta": {"quota": quota * quantity, "users": users * quantity},
        "line_items": [
            {
                "sku": sku,
                "name": f"Plan {sku}",
                "quantity": quantity,
                "plan_type": plan_type,
                "quota": quota * quantity,
                "users": users * quantity,
            }
        ],
        "billing": {
            "first_name": "Direccion",
            "last_name": "Medica",
            "company": company,
            "email": email,
        },
        "meta_data": [{"key": "_billing_cif_nif", "value": cif}],
    }


def test_new_company_with_base_plan_provisions_tenant_and_owner(client, db_conn, outbox):
    payload = _wc_payload(
        email="owner@clinicasur.es",
        cif="B99112233",
        company="Clinica Sur",
        sku="PLAN-BASE",
        plan_type="base",
        quota=100,
        users=10,
        has_base_plan=True,
    )

    resp = client.post("/api/v1/webhooks/woocommerce", json=payload)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["quota_limit"] == 100
    assert body["max_accounts"] == 10

    with db_conn.cursor() as cur:
        cur.execute("SELECT * FROM tenants WHERE tenant_id = %s", (body["tenant_id"],))
        tenant = cur.fetchone()
        assert tenant is not None
        assert tenant["cif_nif"] == "B99112233"
        assert tenant["quota_limit"] == 100
        assert tenant["max_accounts"] == 10

    assert len(outbox["activation"]) == 1
    assert outbox["activation"][0]["is_upgrade"] is False


def test_new_company_cannot_buy_quota_addon_without_base_plan(client, db_conn, outbox):
    payload = _wc_payload(
        email="nuevo@sinbase.es",
        cif="B00001111",
        company="Clinica Sin Base",
        sku="ADDON-QUOTA",
        plan_type="addon_quota",
        quota=500,
        users=0,
        has_base_plan=False,
    )

    resp = client.post("/api/v1/webhooks/woocommerce", json=payload)
    assert resp.status_code == 400
    assert "Plan Inicial" in resp.json()["detail"]

    with db_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM tenants WHERE cif_nif = 'B00001111'")
        assert cur.fetchone() is None

    assert len(outbox["activation"]) == 0


def test_new_company_cannot_buy_users_addon_without_base_plan(client, db_conn, outbox):
    payload = _wc_payload(
        email="usuarios@sinbase.es",
        cif="B00002222",
        company="Clinica Usuarios Sin Base",
        sku="ADDON-USERS",
        plan_type="addon_users",
        quota=0,
        users=15,
        has_base_plan=False,
    )

    resp = client.post("/api/v1/webhooks/woocommerce", json=payload)
    assert resp.status_code == 400
    assert "Plan Inicial" in resp.json()["detail"]

    with db_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM tenants WHERE cif_nif = 'B00002222'")
        assert cur.fetchone() is None

    assert len(outbox["activation"]) == 0


def test_existing_company_can_upgrade_only_quota(client, db_conn, outbox):
    base_payload = _wc_payload(
        email="admin@clinicacentro.es",
        cif="B44556677",
        company="Clinica Centro",
        sku="PLAN-BASE",
        plan_type="base",
        quota=100,
        users=10,
        has_base_plan=True,
    )
    r1 = client.post("/api/v1/webhooks/woocommerce", json=base_payload)
    assert r1.status_code == 200
    tenant_id = r1.json()["tenant_id"]

    addon_payload = _wc_payload(
        email="admin@clinicacentro.es",
        cif="B44556677",
        company="Clinica Centro",
        sku="ADDON-QUOTA",
        plan_type="addon_quota",
        quota=500,
        users=0,
        has_base_plan=False,
    )
    r2 = client.post("/api/v1/webhooks/woocommerce", json=addon_payload)
    assert r2.status_code == 200, r2.text
    assert r2.json()["tenant_id"] == tenant_id
    assert r2.json()["quota_limit"] == 600
    assert r2.json()["max_accounts"] == 10

    assert len(outbox["activation"]) == 2
    assert outbox["activation"][1]["is_upgrade"] is True


def test_existing_company_can_upgrade_only_users(client, db_conn, outbox):
    base_payload = _wc_payload(
        email="admin@clinicanorte.es",
        cif="B77889900",
        company="Clinica Norte",
        sku="PLAN-BASE",
        plan_type="base",
        quota=100,
        users=10,
        has_base_plan=True,
    )
    r1 = client.post("/api/v1/webhooks/woocommerce", json=base_payload)
    assert r1.status_code == 200
    tenant_id = r1.json()["tenant_id"]

    addon_payload = _wc_payload(
        email="admin@clinicanorte.es",
        cif="B77889900",
        company="Clinica Norte",
        sku="ADDON-USERS",
        plan_type="addon_users",
        quota=0,
        users=15,
        has_base_plan=False,
    )
    r2 = client.post("/api/v1/webhooks/woocommerce", json=addon_payload)
    assert r2.status_code == 200, r2.text
    assert r2.json()["tenant_id"] == tenant_id
    assert r2.json()["quota_limit"] == 100
    assert r2.json()["max_accounts"] == 25