# الحسابات المؤرشفة، التذكير، ربط الغياب المبرر، الملخص الأسبوعي، والعدّاد
from datetime import datetime, timedelta, timezone

import pytest

from test_branch_isolation import c, in_branch, login, server, shop  # noqa: F401


@pytest.fixture()
def pushes(monkeypatch):
    sent = []
    monkeypatch.setattr(server, "notify", lambda ids, title, body, url="/": sent.extend((i, title, body) for i in ids))
    return sent


def uid(c, h):
    return c.get("/api/auth/me", headers=h).json()["id"]


def day_noon(days=0):
    return datetime.now(timezone.utc).replace(hour=11, minute=0) + timedelta(days=days)


def test_archived_supervisor_is_locked_out(c, shop):
    body = {"full_name": "مراقب سابق", "email": "old@shop.dz", "password": "Secret123", "position_id": shop["pos"], "supervisor": True, "supervise_employees": [shop["eid"]]}
    sid = c.post("/api/employees", json=body, headers=shop["adm"]).json()["id"]
    h = login(c, "old@shop.dz", "Secret123")
    assert c.get("/api/employees", headers=h).status_code == 200
    me = uid(c, h)
    c.put(f"/api/employees/{sid}", json={**body, "password": None, "status": "inactive"}, headers=shop["adm"])
    assert c.get("/api/employees", headers=h).status_code == 401           # الجلسة المفتوحة تتوقف فورًا
    assert c.get("/api/hub/chat/groups", headers=h).status_code == 401
    r = c.post("/api/auth/login", json={"email": "old@shop.dz", "password": "Secret123"})
    assert r.status_code == 401 and r.json()["detail"] == "الحساب معطل"
    assert me not in [x["user_id"] for x in c.get("/api/chat/contacts", headers=shop["emp"]).json()]
    assert c.post("/api/chat/send", json={"to_user_id": me, "text": "س"}, headers=shop["emp"]).status_code == 404
    c.put(f"/api/employees/{sid}", json={**body, "password": None}, headers=shop["adm"])      # إعادة التفعيل تعيد الدخول
    assert c.get("/api/employees", headers=h).status_code == 200
    c.delete(f"/api/employees/{sid}", headers=shop["adm"])


def test_late_requests_reminder_once(c, shop, pushes):
    ids = [c.post("/api/requests", json={"kind": "question", "to": to, "body": "سؤال"}, headers=shop["emp"]).json()["id"] for to in ("manager", "manager", "owner")]
    pushes.clear()
    run = lambda now: in_branch(shop["db"], lambda: server.remind_branch(now))  # noqa: E731
    run(server.now_utc() + timedelta(hours=23))
    assert not pushes
    later = server.now_utc() + timedelta(hours=25)
    run(later)
    boss = uid(c, shop["adm"])
    assert len(pushes) == 2                                                # إشعار واحد مجمَّع للمسيّر، وآخر للمسؤول العام
    assert any(p[0] == boss and p[2].endswith("2") for p in pushes)        # الموجَّه إلى المسؤول العام لا يُحسب للمسيّر
    pushes.clear()
    run(later + timedelta(hours=5))
    assert not pushes
    for i in ids:
        c.post(f"/api/requests/{i}/withdraw", headers=shop["emp"])


def test_inquiry_deadline_reminder(c, shop, pushes):
    c.post("/api/requests", json={"kind": "written_inquiry", "employee_id": shop["eid"], "subject": "تأخر", "body": "لماذا؟", "deadline_hours": 48}, headers=shop["adm"])
    pushes.clear()
    run = lambda h: in_branch(shop["db"], lambda: server.remind_branch(server.now_utc() + timedelta(hours=h)))  # noqa: E731
    run(30)
    assert not pushes
    run(36)
    assert [p[0] for p in pushes] == [uid(c, shop["emp"])] and "12 ساعة" in pushes[0][2]
    run(40)
    assert len(pushes) == 1


def test_no_reminders_at_night(c, shop, monkeypatch):
    calls = []

    async def spy(now):
        calls.append(now)
    monkeypatch.setattr(server, "remind_branch", spy)
    monkeypatch.setattr(server, "push_weekly", spy)
    in_branch(shop["db"], lambda: server.run_reminders(day_noon().replace(hour=22)))
    assert not calls
    in_branch(shop["db"], lambda: server.run_reminders(day_noon()))
    assert calls


def test_excused_absence_clears_only_absence(c, shop):
    put = lambda d, counts, **k: c.put("/api/violations-log/entry", json={"employee_id": shop["eid"], "date": d, "counts": counts, **k}, headers=shop["adm"])  # noqa: E731
    put("2099-05-03", {"absence": 1})
    put("2099-05-04", {"absence": 1, "late": 2}, loss=500)
    put("2099-05-09", {"absence": 1})                                      # خارج أيام التبرير
    rid = c.post("/api/requests", json={"kind": "absence_excuse", "body": "مرض", "fields": {"from_date": "2099-05-03", "to_date": "2099-05-04"}}, headers=shop["emp"]).json()["id"]
    get = lambda h: c.get(f"/api/requests/{rid}", headers=h).json()  # noqa: E731
    assert get(shop["adm"])["absences"] == []                              # لا اقتراح قبل القبول
    assert c.post(f"/api/requests/{rid}/clear-absence", json={"dates": ["2099-05-03"]}, headers=shop["adm"]).status_code == 400
    c.post(f"/api/requests/{rid}/decide", json={"decision": "approved"}, headers=shop["adm"])
    assert [a["date"] for a in get(shop["adm"])["absences"]] == ["2099-05-03", "2099-05-04"] and get(shop["emp"])["absences"] == []
    assert c.post(f"/api/requests/{rid}/clear-absence", json={"dates": ["2099-05-03"]}, headers=shop["emp"]).status_code == 403
    r = c.post(f"/api/requests/{rid}/clear-absence", json={"dates": ["2099-05-03", "2099-05-04", "2099-05-09"]}, headers=shop["adm"])
    assert r.json()["cleared"] == ["2099-05-03", "2099-05-04"]
    logs = in_branch(shop["db"], lambda: server.db.violation_logs.find({"month": "2099-05"}, {"_id": 0}).sort("date", 1).to_list(9))
    assert [(x["date"], x["counts"], x["loss"]) for x in logs] == [("2099-05-04", {"late": 2}, 500), ("2099-05-09", {"absence": 1}, 0)]
    assert get(shop["adm"])["absences"] == [] and "أُلغيت مخالفة الغياب" in get(shop["emp"])["thread"][-1]["text"]


def test_excused_absence_respects_closed_month(c, shop):
    c.put("/api/violations-log/entry", json={"employee_id": shop["eid"], "date": "2099-06-03", "counts": {"absence": 1}}, headers=shop["adm"])
    rid = c.post("/api/requests", json={"kind": "absence_excuse", "body": "مرض", "fields": {"from_date": "2099-06-03"}}, headers=shop["emp"]).json()["id"]
    c.post(f"/api/requests/{rid}/decide", json={"decision": "approved"}, headers=shop["adm"])
    real = server.current_month
    server.current_month = lambda: "2099-07"
    try:
        assert c.get(f"/api/requests/{rid}", headers=shop["adm"]).json()["absences"][0]["closed"] is True
        assert c.post(f"/api/requests/{rid}/clear-absence", json={"dates": ["2099-06-03"]}, headers=shop["adm"]).status_code == 409
    finally:
        server.current_month = real


def test_week_starts_saturday_algiers():
    wr = lambda *a: tuple(d.isoformat() for d in server.week_range(*a))  # noqa: E731
    sat = datetime(2026, 12, 26, 8, tzinfo=timezone.utc)
    assert wr(0, sat) == ("2026-12-26", "2027-01-01") and wr(1, sat) == ("2026-12-19", "2026-12-25")
    assert wr(0, datetime(2026, 12, 25, 23, 30, tzinfo=timezone.utc))[0] == "2026-12-26"   # بعد منتصف الليل في الجزائر


def test_weekly_summary_and_single_push(c, shop, monkeypatch):
    now = datetime(2099, 8, 15, 9, tzinfo=timezone.utc)                    # السبت
    assert now.weekday() == 5
    for d, n in (("2099-08-10", 3), ("2099-08-03", 1), ("2099-08-15", 7)):
        c.put("/api/violations-log/entry", json={"employee_id": shop["eid"], "date": d, "counts": {"late": n}, "loss": 100 * n}, headers=shop["adm"])
    b = next(x for x in in_branch(None, lambda: server.weekly_summary(1, now))["branches"] if x["id"] == shop["bid"])
    assert (b["violations"], b["violations_prev"], b["losses"], b["inspections"]) == (3, 1, 300, 1) and b["top_violation"] == {"label": "تأخر", "count": 3}
    assert c.get("/api/hub/weekly", headers=shop["owner"]).status_code == 200
    assert c.get("/api/hub/weekly", headers=shop["adm"]).status_code == 403
    sent = []
    monkeypatch.setattr(server, "VAPID_PUBLIC", "p")
    monkeypatch.setattr(server, "VAPID_PRIVATE", "p")
    monkeypatch.setattr(server, "_send_one", lambda sub, payload: sent.append(sub["endpoint"]))
    sub = {"endpoint": "https://push.example/owner", "keys": {"p256dh": "a", "auth": "b"}}
    assert c.post("/api/push/subscribe", json=sub, headers=shop["owner"]).status_code == 200                       # من البوابة
    assert c.post("/api/push/subscribe", json=sub, headers={**shop["owner"], "X-Branch": shop["bid"]}).status_code == 200    # ومن داخل فرع
    for _ in range(2):
        in_branch(None, lambda: server.push_weekly(now))
    assert sent == ["https://push.example/owner"]                          # مرة واحدة لكل أسبوع ودون تكرار الجهاز
    c.post("/api/push/unsubscribe", json={"endpoint": sub["endpoint"]}, headers={**shop["owner"], "X-Branch": shop["bid"]})


def test_summary_counts_unread_only(c, shop):
    n = lambda h: c.get("/api/requests/summary", headers=h).json()["requests"]  # noqa: E731
    a0 = n(shop["adm"])
    rid = c.post("/api/requests", json={"kind": "question", "to": "manager", "body": "س"}, headers=shop["emp"]).json()["id"]
    c.post("/api/requests", json={"kind": "question", "to": "owner", "body": "س"}, headers=shop["emp"])
    assert n(shop["adm"]) == a0 + 1                                        # الموجَّه إلى المسؤول العام لا يُحسب لمسيّر الفرع
    c.get(f"/api/requests/{rid}", headers=shop["adm"])
    assert n(shop["adm"]) == a0
    e0 = n(shop["emp"])
    c.post(f"/api/requests/{rid}/reply", json={"text": "ج"}, headers=shop["adm"])
    assert n(shop["emp"]) == e0 + 1
