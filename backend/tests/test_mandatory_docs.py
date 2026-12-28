# الوثائق الإلزامية: لا دخول للوحة قبل الاطلاع والإجابة الصحيحة
import asyncio
import base64
import io
import json

from test_branch_isolation import c, in_branch, login, server, shop  # noqa: F401
from test_docs_leave_advance import mate, pdf, png  # noqa: F401
from test_followups import pushes, uid  # noqa: F401

QS = [{"q": f"سؤال {i}", "options": ["أ", "ب", "ج"], "correct": i % 3, "hint": f"المادة {i}"} for i in range(6)]


def solve(c, adm, items, wrong=()):
    key = {q["id"]: q["correct"] for d in c.get("/api/documents", headers=adm).json() for q in d["quiz"]}
    return {"items": [{"document_id": d["id"], "version": d["version"], "answers": {q["id"]: (key[q["id"]] + (q["id"] in wrong)) % 3 for q in d["quiz"]}} for d in items]}


def test_gate_until_read_and_answered(c, shop, mate, pushes):
    adm, emp = shop["adm"], shop["emp"]
    new = lambda t, pos, f: c.post("/api/documents", json={"title": t, "position_ids": pos, "file": f}, headers=adm).json()["id"]  # noqa: E731
    law, prot = new("القانون", [], pdf(2)), new("البروتوكول", [shop["pos"]], png())
    new("وثيقة عادية", [], png())
    assert c.get("/api/me/gate", headers=emp).json() == {"items": []}            # غير إلزامية افتراضيًا
    put = lambda d, b, h=adm: c.put(f"/api/documents/{d}/gate", json=b, headers=h)  # noqa: E731
    assert put(law, {"mandatory": True, "quiz": QS}, emp).status_code == 403
    assert put(law, {"mandatory": True, "quiz": [{**QS[0], "correct": 3}]}).status_code == 400
    assert put(law, {"mandatory": True, "quiz": [{**QS[0], "options": ["أ", "أ"]}]}).status_code == 400
    n = len(pushes)
    assert put(law, {"mandatory": True, "ask": 3, "quiz": QS}).status_code == 200
    assert uid(c, emp) in [i for i, t, _b in pushes[n:] if t == "وثيقة إلزامية"]
    r = put(prot, {"mandatory": True, "ask": 2, "quiz": QS[:4]}).json()
    n = len(pushes)
    assert put(prot, r).status_code == 200 and len(pushes) == n                    # حفظ متكرر لا يعيد الإشعار
    raw = c.get("/api/me/gate", headers=emp)
    items = raw.json()["items"]
    assert sorted((d["title"], len(d["quiz"])) for d in items) == [("البروتوكول", 2), ("القانون", 3)]
    assert "correct" not in raw.text and "hint" not in raw.text                    # لا تسريب للأجوبة
    assert c.get("/api/me/gate", headers=emp).json()["items"] == items             # الأسئلة ثابتة للعامل
    assert [d["title"] for d in c.get("/api/me/gate", headers=mate["h"]).json()["items"]] == ["القانون"]
    assert c.get("/api/me/gate", headers=adm).json() == {"items": []} and c.get("/api/me/gate", headers=shop["owner"]).json() == {"items": []}
    # الإجابة قبل الاطلاع مرفوضة ولا تُسجَّل
    assert c.post("/api/me/gate/quiz", json=solve(c, adm, items), headers=emp).status_code == 400
    for d in items:
        c.post(f"/api/documents/{d['id']}/ack", json={"version": d["version"]}, headers=emp)
    # خطأ واحد في القانون: البروتوكول يُحتسب، والقانون يبقى
    bad = next(d for d in items if d["id"] == law)["quiz"][0]["id"]
    x = c.post("/api/me/gate/quiz", json=solve(c, adm, items, {bad}), headers=emp).json()
    assert x["passed"] is False and [w["id"] for w in x["wrong"]] == [bad] and x["wrong"][0]["hint"].startswith("المادة")
    left = c.get("/api/me/gate", headers=emp).json()["items"]
    assert [d["id"] for d in left] == [law] and left[0]["ack_at"]
    # إجابة ناقصة = خطأ
    assert c.post("/api/me/gate/quiz", json={"items": [{"document_id": law, "version": 1, "answers": {}}]}, headers=emp).json()["passed"] is False
    assert c.post("/api/me/gate/quiz", json=solve(c, adm, left), headers=emp).json() == {"passed": True, "wrong": []}
    assert c.get("/api/me/gate", headers=emp).json() == {"items": []}
    p = next(p for d in c.get("/api/documents", headers=adm).json() if d["id"] == law for p in d["people"] if p["employee_id"] == shop["eid"])
    assert p["attempts"] == 3 and p["passed_at"] and p["at"]
    # تعديل الأسئلة لا يعيد من اجتاز؛ نسخة جديدة تعيد الجميع
    put(law, {"mandatory": True, "ask": 3, "quiz": QS[:3]})
    assert c.get("/api/me/gate", headers=emp).json() == {"items": []}
    c.put(f"/api/documents/{law}", json={"title": "القانون", "position_ids": [], "file": png()}, headers=adm)
    again = c.get("/api/me/gate", headers=emp).json()["items"]
    assert [(d["id"], d["version"], d["ack_at"]) for d in again] == [(law, 2, None)]
    assert c.post("/api/me/gate/quiz", json={"items": [{"document_id": law, "version": 1, "answers": {}}]}, headers=emp).status_code == 409
    # إلزامية بلا أسئلة: يكفي الاطلاع. وإلغاء الإلزام يفتح اللوحة فورًا
    put(law, {"mandatory": True, "ask": 0, "quiz": []})
    c.post(f"/api/documents/{law}/ack", json={"version": 2}, headers=emp)
    assert c.get("/api/me/gate", headers=emp).json() == {"items": []}
    assert c.get("/api/me/gate", headers=mate["h"]).json()["items"]
    put(law, {"mandatory": False})
    assert c.get("/api/me/gate", headers=mate["h"]).json() == {"items": []}


def test_page_margins_trimmed():
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1000, 1400), "white")
    ImageDraw.Draw(im).rectangle((100, 100, 900, 1300), fill="black")
    b = io.BytesIO()
    im.save(b, "JPEG")
    size = lambda s: Image.open(io.BytesIO(base64.b64decode(s))).size  # noqa: E731
    w, h = size(server.trim_page("a", 1, 1, base64.b64encode(b.getvalue()).decode()))
    assert 800 <= w <= 850 and 1200 <= h <= 1240
    b = io.BytesIO()
    Image.new("RGB", (1000, 1400), "white").save(b, "JPEG")
    blank = base64.b64encode(b.getvalue()).decode()
    assert server.trim_page("a", 1, 2, blank) == blank and server.trim_page("a", 1, 3, "تالف") == "تالف"


def test_gates_from_server_disk(c, shop, tmp_path):
    did = c.post("/api/documents", json={"title": "قانون القرص", "position_ids": [shop["pos"]], "file": png()}, headers=shop["adm"]).json()["id"]

    def run(dry):
        (tmp_path / "manifest.json").write_text(json.dumps({"dry_run": dry, "gates": [{"title": "قانون القرص", "ask": 2, "quiz": QS}, {"title": "غير موجودة", "quiz": QS}]}), encoding="utf-8")
        return asyncio.run(server.import_documents(tmp_path))["gates"]
    mine = lambda: next(d for d in c.get("/api/documents", headers=shop["adm"]).json() if d["id"] == did)  # noqa: E731
    g = run(True)
    assert g[0]["branches"] == [{"branch": "محل", "employees": 1, "questions": 6}] and g[1]["error"] and mine()["mandatory"] is False
    run(False)
    assert mine()["mandatory"] is True and len(mine()["quiz"]) == 6 and mine()["ask"] == 2
