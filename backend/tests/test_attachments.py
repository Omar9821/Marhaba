# المرفقات في المحادثات الفردية والنماذج
import base64

from test_branch_isolation import c, in_branch, login, server, shop  # noqa: F401

PDF = {"name": "شهادة طبية.pdf", "type": "application/pdf", "data": base64.b64encode(b"%PDF-1").decode()}
PNG = {"name": "a.png", "type": "image/png", "data": base64.b64encode(b"\x89PNG").decode()}


def other_worker(c, shop):
    e = c.post("/api/employees", json={"full_name": "زميل", "email": f"z.{shop['eid'][:6]}@shop.dz", "password": "Secret123", "position_id": shop["pos"]}, headers=shop["adm"])
    return login(c, f"z.{shop['eid'][:6]}@shop.dz", "Secret123") if e.status_code == 200 else None


def test_chat_files_private_to_pair(c, shop):
    boss = c.get("/api/auth/me", headers=shop["adm"]).json()["id"]
    emp = c.get("/api/auth/me", headers=shop["emp"]).json()["id"]
    send = lambda **k: c.post("/api/chat/send", json={"to_user_id": boss, **k}, headers=shop["emp"])  # noqa: E731
    assert send().status_code == 400                                       # لا نص ولا ملف
    assert send(files=[{**PDF, "name": "x.exe"}]).status_code == 400
    assert send(files=[PNG] * 6).status_code == 400
    assert c.get(f"/api/chat/with/{emp}", headers=shop["adm"]).json()["messages"] == []      # الرسالة المرفوضة لا تترك أثرًا
    assert send(files=[PDF, PNG]).status_code == 200
    m = c.get(f"/api/chat/with/{emp}", headers=shop["adm"]).json()["messages"][-1]
    assert m["text"] == "" and [f["name"] for f in m["files"]] == ["شهادة طبية.pdf", "a.png"]
    assert c.get("/api/chat", headers=shop["adm"]).json()[0]["last_text"].startswith("📎")
    fid = m["files"][0]["id"]
    assert c.get(f"/api/chat/with/{emp}/files/{fid}", headers=shop["adm"]).json()["data"] == PDF["data"]
    z = other_worker(c, shop)
    assert c.get(f"/api/chat/with/{boss}/files/{fid}", headers=z).status_code == 404
    assert c.get(f"/api/chat/with/{emp}/files/{fid}", headers=z).status_code == 404


def test_request_files_and_reply(c, shop):
    r = c.post("/api/requests", json={"kind": "absence_excuse", "fields": {"from_date": "2099-03-01"}, "files": [PDF]}, headers=shop["emp"])
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    d = c.get(f"/api/requests/{rid}", headers=shop["adm"]).json()
    f = d["thread"][0]["files"][0]
    assert d["fields"]["has_document"] is True and f["name"] == PDF["name"]
    assert c.get(f"/api/requests/{rid}/files/{f['id']}", headers=shop["adm"]).json()["data"] == PDF["data"]
    assert c.get(f"/api/requests/{rid}/files/{f['id']}", headers=login(c, "admin@company.dz", "Admin@123")).status_code == 404     # فرع آخر
    assert c.post(f"/api/requests/{rid}/reply", json={}, headers=shop["adm"]).status_code == 400
    assert c.post(f"/api/requests/{rid}/reply", json={"files": [PNG]}, headers=shop["adm"]).status_code == 200
    assert c.get(f"/api/requests/{rid}", headers=shop["emp"]).json()["thread"][-1]["files"][0]["name"] == "a.png"


def test_anonymous_and_owner_only_files(c, shop):
    r = c.post("/api/requests", json={"kind": "complaint", "to": "owner", "anonymous": True, "subject": "س", "body": "ن", "files": [{**PDF, "name": "ملف بائع.pdf"}]}, headers=shop["emp"]).json()
    ow = {**shop["owner"], "X-Branch": shop["bid"]}
    d = c.get(f"/api/requests/{r['id']}", headers=ow).json()
    f = d["thread"][0]["files"][0]
    assert f["name"] == "مرفق-1.pdf" and "بائع" not in str(d)               # اسم الملف لا يكشف صاحب الشكوى
    assert "بائع" not in str(c.get(f"/api/requests/{r['id']}/files/{f['id']}", headers=ow).json())
    assert c.get(f"/api/requests/{r['id']}/files/{f['id']}", headers=shop["adm"]).status_code == 404   # الموجَّه إلى المسيّر العام
