# استقلال كل فرع: المستلمون، التسميات، أنواع العمولة، ونظام منح ورشة الزجاج
import asyncio
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("mongomock_motor")
from cryptography.fernet import Fernet  # noqa: E402

os.environ.update(MONGO_URL="mongodb://x", DB_NAME="t4", JWT_SECRET="s", ENCRYPTION_KEY=Fernet.generate_key().decode(),
                  ADMIN_EMAIL="admin@company.dz", ADMIN_PASSWORD="Admin@123", INSPECTOR_EMAIL="inspector@company.dz", OWNER_EMAIL="owner@company.dz", OWNER_PASSWORD="Owner@123456")
import motor.motor_asyncio as m  # noqa: E402
import mongomock_motor  # noqa: E402

m.AsyncIOMotorClient = lambda *a, **k: mongomock_motor.AsyncMongoMockClient()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient  # noqa: E402

import server  # noqa: E402


@pytest.fixture(scope="module")
def c():
    with TestClient(server.app) as cl:
        yield cl


def login(c, email, pw):
    r = c.post("/api/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


@pytest.fixture(scope="module")
def shop(c):
    """فرع تجاري بعامل بلا مسؤول."""
    ow = login(c, "owner@company.dz", "Owner@123456")
    k = server.new_id()[:6]      # بريد فريد: قد يُستعمل الفرع التجريبي في أكثر من ملف اختبار
    bid = c.post("/api/hub/branches", json={"name": "محل", "activity": "commercial", "admin_email": f"boss.{k}@shop.dz", "admin_password": "Secret123"}, headers=ow).json()["id"]
    adm = login(c, f"boss.{k}@shop.dz", "Secret123")
    pos = c.get("/api/positions", headers=adm).json()[0]["id"]
    e = c.post("/api/employees", json={"full_name": "بائع", "email": f"w.{k}@shop.dz", "password": "Secret123", "position_id": pos}, headers=adm).json()
    yield {"owner": ow, "bid": bid, "adm": adm, "pos": pos, "eid": e["id"], "emp": login(c, f"w.{k}@shop.dz", "Secret123"), "db": f"{server.MAIN_DB_NAME}_b_{bid}"}
    c.put(f"/api/hub/branches/{bid}", json={"active": False}, headers=ow)      # لا يؤثر على بقية ملفات الاختبار


def in_branch(db_name, fn):
    async def run():
        with server.use_branch(db_name):
            return await fn()
    return asyncio.run(run())


def test_no_supervisor_goes_to_branch_manager(c, shop):
    r = c.get("/api/requests/recipients", headers=shop["emp"]).json()
    assert [x["key"] for x in r] == ["manager", "owner"]
    rid = c.post("/api/requests", json={"kind": "leave_exit", "to": "supervisor", "fields": {"date": "2099-01-01", "from_time": "10:00"}}, headers=shop["emp"]).json()["id"]
    d = c.get(f"/api/requests/{rid}", headers=shop["adm"]).json()
    assert d["to"] == "manager" and d["to_label"] == "المسيّر"
    # لا يصل إلى فرع الورشة
    assert all(x["id"] != rid for x in c.get("/api/requests", headers=login(c, "admin@company.dz", "Admin@123")).json())


def test_own_supervisor_is_named_with_neutral_title(c, shop):
    sup = {"full_name": "رئيس المحل", "email": "s@shop.dz", "password": "Secret123", "position_id": shop["pos"], "supervisor": True, "supervise_employees": [shop["eid"]]}
    sid = c.post("/api/employees", json=sup, headers=shop["adm"]).json()["id"]
    r = c.get("/api/requests/recipients", headers=shop["emp"]).json()
    assert r[0] == {"key": "supervisor", "label": "المسؤول المباشر", "names": ["رئيس المحل"]}
    rid = c.post("/api/requests", json={"kind": "complaint", "to": "supervisor", "subject": "س", "body": "ن"}, headers=shop["emp"]).json()["id"]
    row = next(x for x in c.get("/api/requests", headers=shop["emp"]).json() if x["id"] == rid)
    assert row["to"] == "supervisor" and row["to_label"] == "المسؤول المباشر"
    # مسؤول مؤرشف لا يُعرض
    c.put(f"/api/employees/{sid}", json={**sup, "password": None, "status": "inactive"}, headers=shop["adm"])
    assert [x["key"] for x in c.get("/api/requests/recipients", headers=shop["emp"]).json()] == ["manager", "owner"]


def test_workshop_keeps_its_title(c):
    r = c.get("/api/requests/recipients", headers=login(c, "employee@company.dz", "Employee@123")).json()
    assert r[0]["key"] == "supervisor" and r[0]["label"] == "مسؤول الورشة"


def test_glass_bonus_system_only_in_workshop(c, shop):
    main = login(c, "admin@company.dz", "Admin@123")
    assert c.get("/api/bonus/month?month=2099-01", headers=main).status_code == 200
    assert c.get("/api/bonus/month?month=2099-01", headers=shop["adm"]).status_code == 403
    assert c.put("/api/bonus/roles", json={"roles": {shop["eid"]: "cutter"}}, headers=shop["adm"]).status_code == 403
    assert c.put("/api/bonus/inputs", json={"month": "2099-01"}, headers=shop["adm"]).status_code == 403
    # دور قديم باقٍ في فرع تجاري لا يُدخل صيغة الورشة في البوابة
    in_branch(shop["db"], lambda: server.db.employees.update_one({"id": shop["eid"]}, {"$set": {"bonus_role": "team"}}))
    in_branch(shop["db"], lambda: server.db.sheet_months.insert_one({"month": "2099-01", "turnover": 50_000_000.0}))
    b = next(x for x in c.get("/api/hub/overview?month=2099-01", headers=shop["owner"]).json()["branches"] if x["id"] == shop["bid"])
    assert b["bonus"] == b["payable"] and b["waste_ratio"] is None


def test_margin_is_per_branch(c, shop):
    main = login(c, "admin@company.dz", "Admin@123")
    p = c.put("/api/bonus/params", json={"params": {"gross_margin": 0.2, "workshop_rate": 0.9}}, headers=shop["adm"]).json()
    assert p["gross_margin"] == 0.2 and p["workshop_rate"] == 0.002
    assert c.get("/api/bonus/params", headers=main).json()["gross_margin"] == 0.33


def test_default_types_follow_activity(c, shop):
    async def drop():
        await server.db.settings.update_one({"id": "sheet_params"}, {"$unset": {"commission_types": ""}})
    ids = lambda: {t["id"] for t in c.get("/api/sheet/params", headers=shop["adm"]).json()["commission_types"]}  # noqa: E731
    in_branch(shop["db"], drop)
    assert ids() == {"commercial", "pool"}
    # نوع قديم مستعمل فعلًا يبقى حتى لا تتغير منحة صاحبه
    in_branch(shop["db"], lambda: server.db.employees.update_one({"id": shop["eid"]}, {"$set": {"perf_type": "finance"}}))
    assert ids() == {"commercial", "pool", "finance"}


def test_clean_foreign_defaults(c, shop):
    types = server.sheet.clean_commission_types(server.sheet.DEFAULT_COMMISSION_TYPES)
    types[2]["rate"] = 0.0

    async def run():
        await server.db.settings.update_one({"id": "sheet_params"}, {"$set": {"commission_types": types}})
        await server.db.settings.update_one({"id": "migrations"}, {"$unset": {"foreign_defaults": ""}})
        await server.db.positions.insert_one({"id": "cut", "name": "تقطيع", "perf_type": "cutting", "kpis": [], "post_weight": None})
        await server.clean_foreign_defaults()
        p = await server.db.settings.find_one({"id": "sheet_params"})
        bak = await server.db.settings.find_one({"id": "removed_defaults"})
        return {t["id"] for t in p["commission_types"]}, await server.db.positions.count_documents({"id": "cut"}), bak
    ids, n, bak = in_branch(shop["db"], run)
    assert ids == {"commercial", "finance", "pool"} and n == 0          # finance مستعمل فيبقى، cutting غير مستعمل فيُنزع
    assert [t["id"] for t in bak["commission_types"]] == ["cutting"]
    # الورشة لا تُمسّ
    in_branch(server.MAIN_DB_NAME, server.clean_foreign_defaults)
    main = c.get("/api/sheet/params", headers=login(c, "admin@company.dz", "Admin@123")).json()
    assert {"commercial", "finance", "cutting", "pool"} <= {t["id"] for t in main["commission_types"]}
