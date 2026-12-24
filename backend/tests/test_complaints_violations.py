# اختبار: وجهة الشكوى/الاستفسار، الإرسال دون اسم، وسجل مخالفات الموظف بأثرها على المنحة
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("mongomock_motor")
from cryptography.fernet import Fernet  # noqa: E402

os.environ.update(MONGO_URL="mongodb://x", DB_NAME="t3", JWT_SECRET="s", ENCRYPTION_KEY=Fernet.generate_key().decode(),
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
def H(c):
    h = {"adm": login(c, "admin@company.dz", "Admin@123"), "insp": login(c, "inspector@company.dz", "Inspector@123"),
         "emp": login(c, "employee@company.dz", "Employee@123"), "own": login(c, "owner@company.dz", "Owner@123456")}
    b = c.get("/api/hub/branches", headers=h["own"]).json()
    h["own_b"] = {**h["own"], "X-Branch": (b[0]["id"] if isinstance(b, list) else b["branches"][0]["id"])}
    return h


def test_complaint_to_supervisor_visible_to_inspector(c, H):
    rid = c.post("/api/requests", json={"kind": "complaint", "to": "supervisor", "subject": "ش", "body": "نص"}, headers=H["emp"]).json()["id"]
    d = c.get(f"/api/requests/{rid}", headers=H["insp"]).json()
    assert d["to"] == "supervisor" and d["to_label"] == "مسؤول الورشة"
    assert c.get(f"/api/requests/{rid}", headers=H["adm"]).status_code == 200


def test_complaint_to_owner_hidden_from_branch_admin(c, H):
    rid = c.post("/api/requests", json={"kind": "complaint", "to": "owner", "subject": "عن المسيّر", "body": "نص"}, headers=H["emp"]).json()["id"]
    assert c.get(f"/api/requests/{rid}", headers=H["adm"]).status_code == 404
    assert c.get(f"/api/requests/{rid}", headers=H["insp"]).status_code == 404
    assert all(x["id"] != rid for x in c.get("/api/requests", headers=H["adm"]).json())
    # المسيّر العام داخل الفرع يراه ويردّ عليه
    d = c.get(f"/api/requests/{rid}", headers=H["own_b"]).json()
    assert d["to_label"] == "المسيّر العام"
    assert c.post(f"/api/requests/{rid}/reply", json={"text": "تلقّينا شكواك"}, headers=H["own_b"]).status_code == 200
    assert c.get(f"/api/requests/{rid}", headers=H["emp"]).json()["status"] == "answered"


def test_question_can_target_owner(c, H):
    r = c.post("/api/requests", json={"kind": "question", "to": "owner", "subject": "س", "body": "؟"}, headers=H["emp"])
    assert r.status_code == 200
    assert c.get(f"/api/requests/{r.json()['id']}", headers=H["adm"]).status_code == 404


def test_anonymous_complaint_hides_identity(c, H):
    me = c.get("/api/auth/me", headers=H["emp"]).json()
    rid = c.post("/api/requests", json={"kind": "complaint", "anonymous": True, "to": "manager", "subject": "مجهولة", "body": "نص"}, headers=H["emp"]).json()["id"]
    d = c.get(f"/api/requests/{rid}", headers=H["adm"]).json()
    assert d["anonymous"] and d["employee_name"] == "مجهول" and d["created_by"] == "مجهول" and "employee_id" not in d
    assert all(t["by_name"] == "مجهول" for t in d["thread"])
    row = [x for x in c.get("/api/requests", headers=H["adm"]).json() if x["id"] == rid][0]
    assert row["employee_name"] == "مجهول" and "employee_id" not in row and row["anonymous"]
    # صاحبها يرى اسمه ويستلم الردود
    mine = c.get(f"/api/requests/{rid}", headers=H["emp"]).json()
    assert mine["is_mine"] and mine["employee_name"] != "مجهول"
    assert c.post(f"/api/requests/{rid}/reply", json={"text": "نحقّق"}, headers=H["adm"]).status_code == 200
    assert c.get(f"/api/requests/{rid}", headers=H["emp"]).json()["status"] == "answered"
    # ردّ العامل يبقى مجهولًا عند المسيّر
    assert c.post(f"/api/requests/{rid}/reply", json={"text": "شكرًا"}, headers=H["emp"]).status_code == 200
    d = c.get(f"/api/requests/{rid}", headers=H["adm"]).json()
    assert [t["by_name"] for t in d["thread"] if t["by_role"] == "employee"] == ["مجهول", "مجهول"]


def test_anonymous_only_for_complaints(c, H):
    rid = c.post("/api/requests", json={"kind": "question", "anonymous": True, "subject": "س", "body": "؟"}, headers=H["emp"]).json()["id"]
    d = c.get(f"/api/requests/{rid}", headers=H["adm"]).json()
    assert not d["anonymous"] and d["employee_name"] != "مجهول"


def test_non_anonymous_unchanged(c, H):
    rid = c.post("/api/requests", json={"kind": "complaint", "subject": "علنية", "body": "نص"}, headers=H["emp"]).json()["id"]
    d = c.get(f"/api/requests/{rid}", headers=H["adm"]).json()
    assert not d["anonymous"] and d["employee_name"] != "مجهول" and d["employee_id"]


def _emp_id(c, H):
    return c.get("/api/auth/me", headers=H["emp"]).json()["employee_id"]


def test_violation_timeline(c, H):
    eid = _emp_id(c, H)
    t0 = c.get("/api/me/violations?month=2099-02", headers=H["emp"]).json()
    assert t0["entries"] == [] and t0["clean"]["q"] == 1.0
    # المراقب يضيف تأخرًا، ثم المسيّر يضيف مخالفة نظافة وخسارة
    assert c.put("/api/violations-log/entry", json={"employee_id": eid, "date": "2099-02-03", "counts": {"late": 1}, "loss": 0, "note": "تأخر 20 دقيقة"}, headers=H["insp"]).status_code == 200
    assert c.put("/api/violations-log/entry", json={"employee_id": eid, "date": "2099-02-10", "counts": {"cleanliness": 1}, "loss": 5000, "note": "ورشة غير مرتبة"}, headers=H["adm"]).status_code == 200
    t = c.get("/api/me/violations?month=2099-02", headers=H["emp"]).json()
    assert t["inspections"] == 2 and t["count"] == 2 and t["loss_total"] == 0   # الخسارة مخفية عن الموظف
    new, old = t["entries"][0], t["entries"][1]                       # الأحدث أولًا
    assert old["date"] == "2099-02-03" and old["added_by_label"] == "مسؤول / مراقب" and old["note"] == "تأخر 20 دقيقة"
    assert old["added_at"] and "T" in old["added_at"]                 # تاريخ ووقت الإضافة
    assert old["items"][0]["label"] == "تأخر" and "وزنها" in old["items"][0]["impact_label"]
    assert new["added_by_label"] == "المسيّر" and new["items"][0]["impact"] == "hygiene"
    # الأثر تراكمي: النتيجة تنزل بعد كل تفتيش والمعامل كذلك
    assert old["effect"]["q_before"] == 1.0 and old["effect"]["q_delta"] < 0
    assert new["effect"]["q_before"] == pytest.approx(old["effect"]["q_after"]) and new["effect"]["q_delta"] < 0
    assert t["now"]["q"] == pytest.approx(new["effect"]["q_after"]) and t["now"]["q"] < 1.0
    assert t["now"]["r"] is not None and t["now"]["r"] <= t["clean"]["r"]
    assert {"late", "cleanliness", "phone"} <= {r["group"] for r in t["rules"]}     # كل مخالفة بقاعدتها المستقلة
    # المبلغ مخفي عن العامل ما لم يُظهره المسيّر
    assert t["amount_visible"] is False and new["effect"]["t_after"] is None


def test_violation_timeline_staff_and_history(c, H):
    eid = _emp_id(c, H)
    c.put("/api/violations-log/entry", json={"employee_id": eid, "date": "2099-02-03", "counts": {"late": 2}, "loss": 0, "note": "عُدّل"}, headers=H["adm"])
    t = c.get(f"/api/employees/{eid}/violations?month=2099-02", headers=H["adm"]).json()
    e = [x for x in t["entries"] if x["date"] == "2099-02-03"][0]
    assert e["edited"] and e["items"][0]["count"] == 2 and e["added_by_label"] == "مسؤول / مراقب"   # من أضافها أولًا يبقى
    assert t["amount_visible"] is True
    # عامل لا يقرأ مخالفات غيره
    assert c.get(f"/api/employees/{eid}/violations", headers=H["emp"]).status_code == 403


def test_violation_timeline_permission(c, H):
    p = c.get("/api/permissions", headers=H["adm"]).json()["perms"]
    p["employee"]["view_violations"] = False
    c.put("/api/permissions", json=p, headers=H["adm"])
    assert c.get("/api/me/violations", headers=H["emp"]).status_code == 403
    p["employee"]["view_violations"] = True
    c.put("/api/permissions", json=p, headers=H["adm"])


def test_hub_inbox_lists_owner_mail_across_branches(c, H):
    rid = c.post("/api/requests", json={"kind": "complaint", "anonymous": True, "to": "owner", "subject": "صندوق", "body": "نص"}, headers=H["emp"]).json()["id"]
    r = c.get("/api/hub/inbox", headers=H["own"])
    assert r.status_code == 200
    d = r.json()
    row = [x for x in d["items"] if x["id"] == rid][0]
    assert row["branch_id"] and row["branch_name"] and row["to_label"] == "المسيّر العام"
    assert row["employee_name"] == "مجهول" and "employee_id" not in row
    assert d["total"] >= 1 and d["unread"] >= 1
    assert c.get("/api/hub/inbox", headers=H["adm"]).status_code in (401, 403)


def test_employee_timeline_hides_loss_and_lists_types(c, H):
    d = c.get("/api/me/violations", headers=H["emp"]).json()
    assert d["loss_total"] == 0 and all(e["loss"] == 0 for e in d["entries"])
    assert all(r["group"] != "loss" for r in d["rules"])
    assert len(d["by_type"]) >= 8 and all({"label", "count", "solo_r_delta"} <= set(t) for t in d["by_type"])
    assert sum(t["count"] for t in d["by_type"]) == d["count"]
    st = c.get(f"/api/employees/{c.get('/api/auth/me', headers=H['emp']).json()['employee_id']}/violations", headers=H["adm"]).json()
    assert "loss_total" in st


def test_employee_changes_own_profile(c, H):
    # لا تغيير بلا كلمة المرور الحالية
    assert c.put("/api/me/profile", json={"new_password": "Newpass1"}, headers=H["emp"]).status_code == 400
    assert c.put("/api/me/profile", json={"email": "x@company.dz", "current_password": "خطأ"}, headers=H["emp"]).status_code == 400
    # الاسم وحده بلا كلمة مرور
    r = c.put("/api/me/profile", json={"name": "اسم جديد"}, headers=H["emp"])
    assert r.status_code == 200 and r.json()["name"] == "اسم جديد"
    # البريد المستخدم عند غيره مرفوض
    assert c.put("/api/me/profile", json={"email": "admin@company.dz", "current_password": "Employee@123"}, headers=H["emp"]).status_code == 400
    assert c.put("/api/me/profile", json={"email": "owner@company.dz", "current_password": "Employee@123"}, headers=H["emp"]).status_code == 400
    # تغيير البريد وكلمة المرور معًا
    r = c.put("/api/me/profile", json={"email": "Emp.New@company.dz", "current_password": "Employee@123", "new_password": "Newpass1"}, headers=H["emp"])
    assert r.status_code == 200 and r.json()["email"] == "emp.new@company.dz"
    assert c.post("/api/auth/login", json={"email": "employee@company.dz", "password": "Employee@123"}).status_code == 401
    assert c.post("/api/auth/login", json={"email": "emp.new@company.dz", "password": "Newpass1"}).status_code == 200
    # المسيّر لا يستعمل هذه الواجهة
    assert c.put("/api/me/profile", json={"name": "س س"}, headers=H["adm"]).status_code == 403
    # إرجاع الحساب كما كان حتى لا تتأثر بقية الاختبارات
    assert c.put("/api/me/profile", json={"email": "employee@company.dz", "name": "موظف", "current_password": "Newpass1", "new_password": "Employee@123"}, headers=H["emp"]).status_code == 200


def test_new_employee_appears_for_chosen_inspector(c, H):
    pos = c.get("/api/positions", headers=H["adm"]).json()[0]["id"]
    sup = c.post("/api/employees", json={"full_name": "مراقب الفريق", "position_id": pos, "email": "team.lead@company.dz", "password": "Lead1234", "supervisor": True, "supervise_employees": []}, headers=H["adm"])
    assert sup.status_code == 200, sup.text
    hs = login(c, "team.lead@company.dz", "Lead1234")
    r = c.post("/api/employees", json={"full_name": "موظف جديد للمراقب", "position_id": pos, "supervised_by": [sup.json()["id"]]}, headers=H["adm"])
    assert r.status_code == 200
    assert "موظف جديد للمراقب" in [e["full_name"] for e in c.get("/api/employees", headers=hs).json()]
    eid = r.json()["id"]
    body = {"full_name": "موظف جديد للمراقب", "position_id": pos, "supervised_by": []}
    assert c.put(f"/api/employees/{eid}", json=body, headers=H["adm"]).status_code == 200
    assert "موظف جديد للمراقب" not in [e["full_name"] for e in c.get("/api/employees", headers=hs).json()]


def test_push_keys_autogenerated_and_badge_in_payload(c, H, monkeypatch):
    import json
    import time
    key = c.get("/api/push/key", headers=H["emp"]).json()["key"]
    assert key and len(key) > 80                               # مفتاح VAPID العام يُولَّد تلقائيًا
    sent = []
    monkeypatch.setattr(server, "_send_one", lambda sub, payload: sent.append(json.loads(payload)) or None)
    assert c.post("/api/push/subscribe", json={"endpoint": "https://push.example/abc123456", "keys": {"p256dh": "x" * 20, "auth": "y" * 8}}, headers=H["emp"]).status_code == 200
    me = c.get("/api/auth/me", headers=H["emp"]).json()
    r = c.put("/api/violations-log/entry", json={"employee_id": me["employee_id"], "date": "2099-03-05", "counts": {"late": 2}, "loss": 0, "note": ""}, headers=H["adm"])
    assert r.status_code == 200
    for _ in range(40):
        if sent:
            break
        time.sleep(0.1)
    assert sent and sent[0]["url"] == "/infractions" and "تأخر × 2" in sent[0]["body"] and sent[0]["badge"] >= 1


def test_daily_output_drives_commission(c, H):
    a = H["adm"]
    p = c.get("/api/sheet/params", headers=a).json()
    types = [t for t in p["commission_types"] if t["id"] != "piece"] + [
        {"id": "piece", "label": "تركيب", "kind": "rate", "rate": 20, "share": 0.4, "threshold": 10, "daily": True, "base_label": "القطع المركّبة", "unit": "قطعة"}]
    assert c.put("/api/sheet/params", headers=a, json={**p, "commission_types": types}).status_code == 200
    emp = c.get("/api/employees", headers=a).json()[0]
    c.put(f"/api/employees/{emp['id']}", headers=a, json={**emp, "perf_type": "piece"}).raise_for_status()
    for d, q in (("2099-06-01", 14), ("2099-06-02", 8), ("2099-06-03", 12)):      # فائض: 4 + 0 + 2 = 6
        assert c.put("/api/output/entry", headers=a, json={"employee_id": emp["id"], "date": d, "qty": q}).status_code == 200
    vl = c.get("/api/violations-log?month=2099-06&date=2099-06-01", headers=a).json()
    o = next(r for r in vl["rows"] if r["employee_id"] == emp["id"])["output"]
    assert o["month_qty"] == 34 and o["month_excess"] == 6 and o["day_qty"] == 14
    row = next(r for r in c.get("/api/sheet?month=2099-06", headers=a).json()["rows"] if r["id"] == emp["id"])
    assert row["base"] == 6 and row["s"] == 120          # 6 × 20 دج


def test_independent_violation_weights(c, H):
    """كل مخالفة بوزنها وحدّها: مخالفة نظافة واحدة لا تُسقط باب الهندام كله، وتزن حسب إعداد المخالفة."""
    a = H["adm"]
    p = c.get("/api/sheet/params", headers=a).json()
    vt = [{**t, "weight": 0.1 if t["code"] == "cleanliness" else 0.02, "limit": 5 if t["code"] == "cleanliness" else 4} for t in p["violation_types"]]
    assert c.put("/api/sheet/params", headers=a, json={**p, "violation_types": vt}).status_code == 200
    eid = _emp_id(c, H)
    assert c.put("/api/violations-log/entry", json={"employee_id": eid, "date": "2099-04-02", "counts": {"cleanliness": 1}, "loss": 0}, headers=a).status_code == 200
    row = next(r for r in c.get("/api/sheet?month=2099-04", headers=a).json()["rows"] if r["id"] == eid)
    it = {x["code"]: x for x in row["items"]}
    assert it["cleanliness"]["earned"] == pytest.approx(0.1 * 0.8) and it["phone"]["score"] == 1.0
    total = sum(x["weight"] for x in row["items"]) + 0.12            # + وزن الخسائر
    assert row["q"] == pytest.approx((total - 0.02) / total)           # نقص 20% من وزن 0.1 فقط
    assert row["wsum"] == pytest.approx(total)


def test_violation_beyond_limit_keeps_deducting_doubled(c, H):
    """بعد الحد تصير الدرجة سالبة وبضعف السرعة، والمعدل الكلي يقف عند 0% فقط."""
    a = H["adm"]
    p = c.get("/api/sheet/params", headers=a).json()
    vt = [{**t, "weight": 0.1 if t["code"] == "cleanliness" else 0.02, "limit": 3} for t in p["violation_types"]]
    assert c.put("/api/sheet/params", headers=a, json={**p, "violation_types": vt}).status_code == 200
    eid = _emp_id(c, H)

    def q_for(n, day):
        c.put("/api/violations-log/entry", json={"employee_id": eid, "date": f"2099-05-{day:02d}", "counts": {"cleanliness": n}, "loss": 0}, headers=a).raise_for_status()
        row = next(r for r in c.get("/api/sheet?month=2099-05", headers=a).json()["rows"] if r["id"] == eid)
        return row

    row = q_for(3, 2)
    total = row["wsum"]
    assert row["q"] == pytest.approx((total - 0.1) / total)                       # عند الحد: صفر من وزنها
    row = q_for(6, 2)                                                               # 3 زائدة → -2 × وزنها
    it = {x["code"]: x for x in row["items"]}
    assert it["cleanliness"]["score"] == pytest.approx(-2.0)
    assert row["q"] == pytest.approx((total - 0.1 - 0.2) / total)
    assert q_for(5, 2)["q"] > q_for(6, 2)["q"] > q_for(7, 2)["q"]                   # يواصل النزول
    assert q_for(500, 2)["q"] == 0.0                                                # لا ينزل تحت 0%


def test_month_closure_flow(c, H):
    a, i = H["adm"], H["insp"]
    eid = _emp_id(c, H)
    m = "2020-01"                                                    # شهر منتهٍ
    assert c.get(f"/api/months/{m}/status", headers=a).json()["closed"] is True       # يُغلق تلقائيًا
    body = {"employee_id": eid, "date": f"{m}-05", "counts": {"late": 1}, "loss": 0, "note": ""}
    assert c.put("/api/violations-log/entry", json=body, headers=i).status_code == 403   # المراقب ممنوع
    assert c.put("/api/violations-log/entry", json=body, headers=a).status_code == 409   # المسيّر يفتح الشهر أولًا
    assert c.put("/api/sheet/turnover", json={"month": m, "turnover": 5}, headers=a).status_code == 409
    assert c.post(f"/api/months/{m}/reopen", headers=i).status_code == 403              # الفتح للمسيّر فقط
    assert c.post(f"/api/months/{m}/reopen", headers=a).status_code == 200
    assert c.put("/api/violations-log/entry", json=body, headers=a).status_code == 200
    assert c.put("/api/violations-log/entry", json=body, headers=i).status_code == 200   # مفتوح: يعمل
    assert c.get(f"/api/sheet?month={m}", headers=a).json()["closed"]["status"] == "reopened"
    assert c.post(f"/api/months/{m}/close", headers=a).status_code == 200
    snap = next(r for r in c.get(f"/api/sheet?month={m}", headers=a).json()["rows"] if r["id"] == eid)
    q0 = snap["q"]
    # تغيير الأوزان لاحقًا لا يغيّر الشهر المغلق
    p = c.get("/api/sheet/params", headers=a).json()
    vt = [{**t, "weight": 0.5 if t["code"] == "late" else t["weight"]} for t in p["violation_types"]]
    c.put("/api/sheet/params", headers=a, json={**p, "violation_types": vt}).raise_for_status()
    again = next(r for r in c.get(f"/api/sheet?month={m}", headers=a).json()["rows"] if r["id"] == eid)
    assert again["q"] == q0 and q0 < 1.0
    assert c.post("/api/months/2099-09/close", headers=a).status_code == 400            # لا يُغلق شهر لم ينتهِ
    assert c.put("/api/violations-log/entry", json={**body, "date": "2099-09-05"}, headers=i).status_code == 200


def test_google_login_disabled(c):
    assert c.post("/api/auth/session", json={"session_id": "x"}).status_code == 403
