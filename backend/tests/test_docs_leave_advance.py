# وثائق العمال، طلب العطلة، التسبيق، ومؤشر المتابعة
import base64
import io
from datetime import date, datetime, timezone

import pytest

from test_branch_isolation import c, in_branch, login, server, shop  # noqa: F401
from test_followups import pushes, uid  # noqa: F401


def png(color="white"):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (300, 400), color).save(b, "PNG")
    return {"name": "p.png", "type": "image/png", "data": base64.b64encode(b.getvalue()).decode()}


def pdf(n=2):
    import pypdfium2 as pdfium
    d = pdfium.PdfDocument.new()
    for _ in range(n):
        d.new_page(595, 842)
    b = io.BytesIO()
    d.save(b)
    return {"name": "p.pdf", "type": "application/pdf", "data": base64.b64encode(b.getvalue()).decode()}


@pytest.fixture(scope="module")
def mate(c, shop):
    """عامل من منصب آخر."""
    pos = c.get("/api/positions", headers=shop["adm"]).json()[1]["id"]
    em = f"m.{shop['eid'][:6]}@shop.dz"
    e = c.post("/api/employees", json={"full_name": "أمين", "email": em, "password": "Secret123", "position_id": pos}, headers=shop["adm"]).json()
    return {"id": e["id"], "pos": pos, "h": login(c, em, "Secret123")}


def test_document_by_position_with_dated_ack(c, shop, mate):
    adm, emp = shop["adm"], shop["emp"]
    assert c.post("/api/documents", json={"title": "ب"}, headers=adm).status_code == 400
    assert c.post("/api/documents", json={"title": "ب", "file": {"name": "x.pdf", "data": base64.b64encode(b"%PDF-xx").decode()}}, headers=adm).status_code == 400
    assert c.post("/api/documents", json={"title": "ب", "file": pdf()}, headers=emp).status_code == 403
    did = c.post("/api/documents", json={"title": "بروتوكول البائع", "position_ids": [shop["pos"]], "file": pdf(2)}, headers=adm).json()["id"]
    mine = c.get("/api/me/documents", headers=emp).json()
    assert [(d["title"], d["pages"], d["ack_at"]) for d in mine] == [("بروتوكول البائع", 2, None)]
    assert base64.b64decode(c.get(f"/api/documents/{did}/pages/2", headers=emp).json()["data"])[:2] == b"\xff\xd8"      # صورة لا ملف أصلي
    assert c.get(f"/api/documents/{did}/pages/3", headers=emp).status_code == 404
    # منصب آخر: لا يراها ولا يفتحها ولا يؤكدها
    assert c.get("/api/me/documents", headers=mate["h"]).json() == []
    assert c.get(f"/api/documents/{did}/pages/1", headers=mate["h"]).status_code == 404
    assert c.post(f"/api/documents/{did}/ack", json={"version": 1}, headers=mate["h"]).status_code == 404
    t = c.post(f"/api/documents/{did}/ack", json={"version": 1}, headers=emp).json()["ack_at"]
    assert "T" in t and c.post(f"/api/documents/{did}/ack", json={"version": 1}, headers=emp).json()["ack_at"] == t     # التاريخ الأول ثابت
    d = c.get("/api/documents", headers=adm).json()[0]
    assert [(p["name"], p["at"]) for p in d["people"]] == [("بائع", t)]
    # نسخة جديدة: الاطلاع من جديد والسجل القديم باقٍ
    assert c.put(f"/api/documents/{did}", json={"title": "بروتوكول البائع", "position_ids": [shop["pos"]], "file": png()}, headers=adm).json()["version"] == 2
    assert c.get("/api/me/documents", headers=emp).json()[0]["ack_at"] is None
    assert c.post(f"/api/documents/{did}/ack", json={"version": 1}, headers=emp).status_code == 409
    assert in_branch(shop["db"], lambda: server.db.document_acks.count_documents({"document_id": did, "version": 1})) == 1
    # تعديل المناصب وحدها لا يصدر نسخة جديدة
    assert c.put(f"/api/documents/{did}", json={"title": "بروتوكول البائع", "position_ids": []}, headers=adm).json()["version"] == 2
    assert len(c.get("/api/me/documents", headers=mate["h"]).json()) == 1
    c.delete(f"/api/documents/{did}", headers=adm)
    assert c.get("/api/me/documents", headers=emp).json() == [] and c.get(f"/api/documents/{did}/pages/1", headers=emp).status_code == 404


def test_hub_publishes_to_branches(c, shop):
    opts = {b["id"]: b for b in c.get("/api/hub/documents/options", headers=shop["owner"]).json()}
    name = next(p["name"] for p in c.get("/api/positions", headers=shop["adm"]).json() if p["id"] == shop["pos"])
    assert name in opts[shop["bid"]]["positions"]
    body = {"title": "وثيقة عامة", "branch_ids": [shop["bid"]], "position_names": [name], "file": png()}
    assert c.post("/api/hub/documents", json=body, headers=shop["adm"]).status_code == 403
    assert c.post("/api/hub/documents", json=body, headers=shop["owner"]).json() == [{"branch": "محل", "version": 1, "employees": 1}]
    assert c.post("/api/hub/documents", json=body, headers=shop["owner"]).json()[0]["version"] == 2        # العنوان نفسه = تحديث لا تكرار
    # منصب غير موجود في أحد الفروع: لا يُنشر شيء في أي فرع
    assert c.post("/api/hub/documents", json={**body, "title": "ج", "branch_ids": [shop["bid"], "main"], "position_names": [name + "؟"]}, headers=shop["owner"]).status_code == 400
    assert [d["title"] for d in c.get("/api/documents", headers=shop["adm"]).json()] == ["وثيقة عامة"]
    assert c.get("/api/documents", headers=login(c, "admin@company.dz", "Admin@123")).json() == []


def test_leave_days_and_overlap(c, shop):
    adm, emp = shop["adm"], shop["emp"]
    ask = lambda h, a, b: c.post("/api/requests", json={"kind": "leave", "to": "manager", "fields": {"leave_type": "annual", "from_date": a, "to_date": b}}, headers=h)  # noqa: E731
    assert ask(emp, "2099-09-10", "2099-09-01").status_code == 400 and ask(emp, "غدا", "").status_code == 400
    r1 = ask(emp, "2099-09-01", "2099-09-10").json()["id"]
    d = c.get(f"/api/requests/{r1}", headers=adm).json()
    assert d["fields"]["days"] == 10 and d["fields"]["leave_label"] == "عطلة سنوية" and d["can_decide"] and d["overlaps"] == []
    em = f"n.{shop['eid'][:6]}@shop.dz"
    c.post("/api/employees", json={"full_name": "زميل البائع", "email": em, "password": "Secret123", "position_id": shop["pos"]}, headers=adm)
    r2 = ask(login(c, em, "Secret123"), "2099-09-10", "2099-09-12").json()["id"]
    assert c.get(f"/api/requests/{r2}", headers=adm).json()["overlaps"] == []             # لم يُقبل الأول بعد
    c.post(f"/api/requests/{r1}/decide", json={"decision": "approved"}, headers=adm)
    assert [o["name"] for o in c.get(f"/api/requests/{r2}", headers=adm).json()["overlaps"]] == ["بائع"]


def test_advance_two_sided_confirmation(c, shop):
    adm, emp = shop["adm"], shop["emp"]
    sup = {"full_name": "رئيس", "email": f"sv.{shop['eid'][:6]}@shop.dz", "password": "Secret123", "position_id": shop["pos"], "supervisor": True, "supervise_employees": [shop["eid"]]}
    sid = c.post("/api/employees", json=sup, headers=adm).json()["id"]
    boss = login(c, sup["email"], "Secret123")
    ask = lambda **k: c.post("/api/requests", json={"kind": "advance", "to": "supervisor", **k}, headers=emp)  # noqa: E731
    assert ask(body="س", fields={"amount": 0}).status_code == 400 and ask(fields={"amount": 5}).status_code == 400
    rid = ask(body="ظرف", fields={"amount": 20000}).json()["id"]
    get = lambda h: c.get(f"/api/requests/{rid}", headers=h).json()  # noqa: E731
    post = lambda p, h, **b: c.post(f"/api/requests/{rid}/{p}", json=b, headers=h).status_code  # noqa: E731
    assert get(adm)["to"] == "manager"
    assert c.get(f"/api/requests/{rid}", headers=boss).status_code == 404                 # المبلغ لا يراه المسؤول المباشر
    assert post("advance-delivered", adm) == 400 and post("advance-received", emp) == 400     # قبل الموافقة
    assert post("decide", adm, decision="approved", amount=30000) == 400
    assert post("decide", adm, decision="approved", amount=15000) == 200
    d = get(emp)
    assert (d["fields"]["amount"], d["fields"]["approved_amount"]) == (20000, 15000) and not d["can_receive"]
    assert post("advance-received", emp) == 400                                          # لم يُسلَّم بعد
    assert post("advance-delivered", emp) == 403 and post("advance-delivered", adm) == 200 and post("advance-delivered", adm) == 400
    assert get(emp)["can_receive"] and not get(adm)["can_close"] and post("decide", adm, decision="closed") == 400
    assert post("advance-received", adm) == 403 and post("advance-received", emp) == 200
    d = get(adm)
    assert d["status"] == "received" and "T" in d["received"]["at"] and "15,000" in d["thread"][-1]["text"] and d["can_close"]
    c.delete(f"/api/employees/{sid}", headers=adm)


def test_followup_same_period_and_visibility(c, shop, mate, pushes):
    put = lambda e, d, **n: c.put("/api/violations-log/entry", json={"employee_id": e, "date": d, "counts": n}, headers=shop["adm"])  # noqa: E731
    look = lambda day: {r["employee_id"]: [w["key"] for w in r["reasons"]] for r in in_branch(shop["db"], lambda: server.followup_list(date(2099, 11, day)))["rows"]}  # noqa: E731
    put(mate["id"], "2099-10-25", absence=5)
    put(shop["eid"], "2099-11-03", absence=1)
    assert "absence" not in look(5).get(shop["eid"], [])                                 # غياب واحد لا يكفي
    put(shop["eid"], "2099-11-08", absence=1, late=4)
    assert "late" not in look(10)[shop["eid"]]                                           # 4 تأخرات لا تكفي
    put(shop["eid"], "2099-11-08", absence=1, late=5, phone=3)
    r = look(10)
    assert set(r[shop["eid"]]) >= {"absence", "late", "drop"} and mate["id"] not in r          # غيابات يوم 25 الماضي خارج فترة المقارنة
    # إشعار واحد لكل سبب، ودون اسم
    now = datetime(2099, 11, 10, 10, tzinfo=timezone.utc)
    for _ in range(2):
        in_branch(shop["db"], lambda: server.remind_followup(now))
    got = [p for p in pushes if p[1] == "عمال يحتاجون متابعة"]
    assert [p[0] for p in got] == [uid(c, shop["adm"])] and "بائع" not in got[0][2]
    assert c.get("/api/followup", headers=shop["emp"]).status_code == 403                 # العامل لا يرى المؤشر
    assert c.get("/api/followup", headers=shop["adm"]).status_code == 200
    assert c.put("/api/followup/settings", json={"min_perf": 1, "absences": 3, "lates": 9}, headers=shop["adm"]).json()["absences"] == 3
    assert shop["eid"] not in look(10)


def test_import_from_server_folder(c, shop, mate, tmp_path):
    import json
    name = next(p["name"] for p in c.get("/api/positions", headers=shop["adm"]).json() if p["id"] == shop["pos"])
    run = lambda **m: ((tmp_path / "manifest.json").write_text(json.dumps(m), encoding="utf-8"), in_branch(None, lambda: server.import_documents(tmp_path)))[1]  # noqa: E731
    assert in_branch(None, lambda: server.import_documents(tmp_path)) is None
    (tmp_path / "a.pdf").write_bytes(base64.b64decode(pdf(1)["data"]))
    item = {"file": "../../a.pdf", "title": "بروتوكول مستورد", "branch_ids": [shop["bid"]], "position_names": [name]}
    rep = run(dry_run=True, items=[item])
    assert rep["items"] == [] and any(b["id"] == shop["bid"] and name in [p["name"] for p in b["positions"]] for b in rep["branches"])
    assert all(set(p) == {"name", "employees"} for b in rep["branches"] for p in b["positions"]) and (tmp_path / "a.pdf").exists()
    rep = run(items=[item, {**item, "title": "ب", "position_names": []}, {**item, "title": "ج", "file": "none.pdf"}])
    assert rep["items"][0]["published"][0]["version"] == 1 and "error" in rep["items"][1] and "error" in rep["items"][2]
    assert not (tmp_path / "a.pdf").exists() and not (tmp_path / "manifest.json").exists() and (tmp_path / "report.json").exists()
    assert "بروتوكول مستورد" in [d["title"] for d in c.get("/api/me/documents", headers=shop["emp"]).json()]
    assert "بروتوكول مستورد" not in [d["title"] for d in c.get("/api/me/documents", headers=mate["h"]).json()]
