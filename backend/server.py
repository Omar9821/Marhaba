import asyncio
import base64
import binascii
import logging
import os
import random
import re
import threading
import uuid
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone, date as date_cls
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Literal, Optional

import bcrypt
import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field
from pymongo import ASCENDING, DESCENDING, IndexModel
from starlette.middleware.cors import CORSMiddleware

import sheet_engine as sheet
import bonus_v2

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

client = AsyncIOMotorClient(os.environ["MONGO_URL"])
MAIN_DB_NAME = os.environ["DB_NAME"]
hub_db = client[MAIN_DB_NAME + "__hub"]   # قاعدة «البوابة العامة»: الفروع + حسابات المسؤول العام

# كل فرع = قاعدة بيانات مستقلة (إعداداته وموظفوه ومخالفاته…). `db` وكيل يختار قاعدة الفرع الحالي من سياق الطلب.
_branch_db: ContextVar[Optional[str]] = ContextVar("branch_db", default=None)


class BranchDB:
    def _d(self):
        name = _branch_db.get()
        if not name:
            raise HTTPException(400, "اختر فرعًا أولًا")
        return client[name]

    def __getattr__(self, name):
        return self._d()[name]

    def __getitem__(self, name):
        return self._d()[name]


db = BranchDB()


@contextmanager
def use_branch(db_name: str):
    tok = _branch_db.set(db_name)
    try:
        yield
    finally:
        _branch_db.reset(tok)


JWT_SECRET = os.environ["JWT_SECRET"]
FERNET = Fernet(os.environ["ENCRYPTION_KEY"].encode())
EMERGENT_SESSION_URL = "https://demobackend.emergentagent.com/auth/v1/env/oauth/session-data"
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Database schema (collections) — every document uses a string `id`, `_id` never leaves the API
#   users              {id, email, name, role: admin|inspector|employee, password_hash?, employee_id?, picture?}
#   user_sessions      {session_token, user_id, expires_at}   (Google login sessions)
#   settings           {id:"global", currency, bonus_mode, point_value, multiplier, salary_rate,
#                       max_ratio, bonus_cap, fund_percent, competitive_percent, competitive_winners,
#                       max_infractions, min_score}
#   positions          {id, name, point_value?, kpis:[{id, name, weight, target, unit}]}
#   employees          {id, full_name, phone_enc, email?, position_id, hire_date, base_salary_enc, status,
#                       perf_type: commercial|finance|cutting|pool, post_weight?}
#   settings (id:"sheet_params")  معاملات «جدول الأداء والمردودية» (انظر sheet_engine.DEFAULT_PARAMS)
#   sheet_months       {month, turnover}                              رقم أعمال الشركة المحصَّل الصافي
#   sheet_entries      {employee_id, month, hygiene, respect, losses, days, base}  unique(employee_id,month)
#   violation_entries  (قديم، يُرحَّل إلى violation_logs)
#   daily_output       {employee_id, date, month, qty}  الإنتاج اليومي (قطع…) للأنواع ذات الأساس اليومي
#   violation_logs     {employee_id, date, month, counts:{code:int}, loss (دج), note}  unique(employee_id,date)
#                      ← عدة تفتيشات في الشهر: كل تاريخ سجل مستقل، والشهر = مجموعها
#   announcements      {id, title, body, audience: all|employees|inspectors|selected, employee_ids, created_by, read_by:[user_id]}
#   requests           {id, ref, kind, to, subject, fields, status, employee_id, thread:[{by_id,by_name,by_role,text,at,type}], due_at, unread_staff/employee}
#   chats / chat_messages  مراسلة ثنائية (pair=[user_id,user_id]) ورسائلها
#   chat_groups {id, name, owner, members:[user_id], unread{uid:n}} · group_messages {id, group_id, from, text, files:[{id,name,type,size}], at} · group_files {id, group_id, name, type, size, data(base64)}
#   settings (id:"permissions")  صلاحيات المراقب والعامل (انظر DEFAULT_PERMS)
# قاعدة البوابة (…__hub): branches {id, name, activity, db_name, active} · owners {id, email, name, password_hash}
#   infraction_types   {id, name, deduction_type: points|percent|amount, value, active}
#   performance_entries{id, employee_id, date, kpi_id, target, achieved}  unique(employee_id,date,kpi_id)
#   infractions        {id, employee_id, type_id, date, note}
# ---------------------------------------------------------------------------
INDEXES: dict[str, list[IndexModel]] = {
    "users": [IndexModel([("id", ASCENDING)], name="id", unique=True),
              IndexModel([("email", ASCENDING)], name="email", unique=True)],
    "user_sessions": [IndexModel([("session_token", ASCENDING)], name="token", unique=True),
                      IndexModel([("expires_at", ASCENDING)], name="ttl", expireAfterSeconds=0)],
    "positions": [IndexModel([("id", ASCENDING)], name="id", unique=True)],
    "employees": [IndexModel([("id", ASCENDING)], name="id", unique=True)],
    "infraction_types": [IndexModel([("id", ASCENDING)], name="id", unique=True)],
    "performance_entries": [
        IndexModel([("employee_id", ASCENDING), ("date", ASCENDING), ("kpi_id", ASCENDING)], name="emp_date_kpi", unique=True),
        IndexModel([("date", ASCENDING)], name="date")],
    "sheet_months": [IndexModel([("month", ASCENDING)], name="month", unique=True)],
    "sheet_entries": [IndexModel([("employee_id", ASCENDING), ("month", ASCENDING)], name="emp_month", unique=True)],
    "violation_entries": [IndexModel([("employee_id", ASCENDING), ("month", ASCENDING)], name="emp_month", unique=True)],
    "month_closures": [IndexModel([("month", ASCENDING)], name="month", unique=True)],
    "daily_output": [IndexModel([("employee_id", ASCENDING), ("date", ASCENDING)], name="emp_date", unique=True)],
    "violation_logs": [IndexModel([("employee_id", ASCENDING), ("date", ASCENDING)], name="emp_date", unique=True),
                       IndexModel([("month", ASCENDING)], name="month")],
    "announcements": [IndexModel([("id", ASCENDING)], name="id", unique=True),
                      IndexModel([("created_at", DESCENDING)], name="created")],
    "requests": [IndexModel([("id", ASCENDING)], name="id", unique=True),
                 IndexModel([("employee_id", ASCENDING), ("updated_at", DESCENDING)], name="emp_updated"),
                 IndexModel([("updated_at", DESCENDING)], name="updated"),
                 IndexModel([("unread_staff", ASCENDING)], name="unread_staff"),
                 IndexModel([("status", ASCENDING), ("kind", ASCENDING)], name="status_kind")],
    "push_subs": [IndexModel([("user_id", ASCENDING), ("endpoint", ASCENDING)], name="user_endpoint", unique=True)],
    "chats": [IndexModel([("id", ASCENDING)], name="id", unique=True),
              IndexModel([("pair", ASCENDING)], name="pair")],
    "chat_messages": [IndexModel([("chat_id", ASCENDING), ("at", ASCENDING)], name="chat_at")],
    "chat_groups": [IndexModel([("id", ASCENDING)], name="id", unique=True), IndexModel([("members", ASCENDING)], name="members")],
    "group_messages": [IndexModel([("group_id", ASCENDING), ("at", ASCENDING)], name="group_at")],
    "group_files": [IndexModel([("id", ASCENDING)], name="id", unique=True)],
    "documents": [IndexModel([("id", ASCENDING)], name="id", unique=True)],
    "document_pages": [IndexModel([("document_id", ASCENDING), ("version", ASCENDING), ("n", ASCENDING)], name="doc_page", unique=True)],
    "document_acks": [IndexModel([("document_id", ASCENDING), ("version", ASCENDING), ("employee_id", ASCENDING)], name="doc_ack", unique=True)],
    "document_quiz": [IndexModel([("document_id", ASCENDING), ("version", ASCENDING), ("employee_id", ASCENDING)], name="doc_quiz", unique=True)],
    "followup_alerts": [IndexModel([("employee_id", ASCENDING), ("month", ASCENDING), ("key", ASCENDING)], name="emp_month_key", unique=True)],
    "infractions": [IndexModel([("id", ASCENDING)], name="id", unique=True),
                    IndexModel([("employee_id", ASCENDING), ("date", DESCENDING)], name="emp_date"),
                    IndexModel([("date", DESCENDING)], name="date")],
}


async def ensure_indexes() -> None:
    for collection, models in INDEXES.items():
        for model in models:
            try:
                await db[collection].create_indexes([model])
            except Exception as exc:
                logger.error("ensure_indexes(%s.%s): %s", collection, model.document["name"], exc)


def new_id() -> str:
    return uuid.uuid4().hex


def enc(value) -> str:
    return FERNET.encrypt(str(value if value is not None else "").encode()).decode()


def dec(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return FERNET.decrypt(value.encode()).decode()
    except InvalidToken:
        return ""


def now_utc():
    return datetime.now(timezone.utc)


app = FastAPI()


@app.get("/health", include_in_schema=False)
@app.head("/health", include_in_schema=False)
async def health():
    return {"status": "ok"}


async def _branch_dep(request: Request) -> None:
    await resolve_branch(request)


api = APIRouter(prefix="/api", dependencies=[Depends(_branch_dep)])
hub = APIRouter(prefix="/api/hub")

# ------------------------------- Models -----------------------------------
DeductionType = Literal["points", "percent", "amount"]


class KPI(BaseModel):
    id: str = Field(default_factory=new_id)
    name: str
    weight: float = Field(ge=0, le=100)
    target: float = Field(ge=0)
    unit: str = ""


class PositionIn(BaseModel):
    name: str = Field(min_length=1)
    point_value: Optional[float] = None
    kpis: List[KPI] = []
    perf_type: str = "pool"                                    # نوع العمولة الافتراضي لهذا المنصب (من أنواع العمولة)
    post_weight: Optional[float] = Field(default=None, ge=0)   # وزن المنصب الافتراضي


class EmployeeIn(BaseModel):
    full_name: str = Field(min_length=1)
    phone: str = ""
    email: Optional[str] = None
    password: Optional[str] = None
    position_id: str
    hire_date: str = ""
    base_salary: float = 0
    status: Literal["active", "inactive"] = "active"
    perf_type: str = Field(default="pool", min_length=1)
    post_weight: Optional[float] = Field(default=None, ge=0)
    supervisor: bool = False                      # صلاحية «مراقب» يمنحها المسير لمسؤول فريق
    supervise_employees: Optional[List[str]] = None  # العمال التابعون له (يحدّدهم المسير بالاسم)
    show_bonus_amount: Optional[bool] = None         # إظهار مبلغ المنحة بالدينار للموظف نفسه (الافتراضي: النسب فقط)
    supervised_by: Optional[List[str]] = None        # المراقبون (معرّفات موظفيهم) الذين يراقبون هذا الموظف؛ None = بلا تغيير


class InfractionTypeIn(BaseModel):
    name: str = Field(min_length=1)
    deduction_type: DeductionType
    value: float = Field(ge=0)
    active: bool = True


class SettingsIn(BaseModel):
    currency: str = "دج"
    bonus_mode: Literal["points", "salary"] = "points"
    point_value: float = Field(ge=0)
    multiplier: float = Field(ge=0)
    salary_rate: float = Field(ge=0, le=100)
    max_ratio: float = Field(ge=100, le=300)
    bonus_cap: float = Field(ge=0)
    fund_percent: float = Field(ge=0, le=100)
    competitive_percent: float = Field(ge=0, le=100)
    competitive_winners: int = Field(ge=0, le=20)
    max_infractions: int = Field(ge=0)
    min_score: float = Field(ge=0, le=300)


class PerfValue(BaseModel):
    kpi_id: str
    target: float = Field(ge=0)
    achieved: float = Field(ge=0)


class PerfBatch(BaseModel):
    employee_id: str
    date: str
    values: List[PerfValue]


class InfractionIn(BaseModel):
    id: str = Field(default_factory=new_id)  # client-generated for offline idempotency
    employee_id: str
    type_id: str
    date: str
    note: str = ""


class LoginIn(BaseModel):
    email: str
    password: str


class SessionIn(BaseModel):
    session_id: str


DEFAULT_SETTINGS = {
    "id": "global", "currency": "دج", "bonus_mode": "points", "point_value": 50.0, "multiplier": 1.0,
    "salary_rate": 30.0, "max_ratio": 120.0, "bonus_cap": 15000.0, "fund_percent": 5.0,
    "competitive_percent": 50.0, "competitive_winners": 1, "max_infractions": 5, "min_score": 50.0,
}

# ------------------------------- Auth -------------------------------------


def hash_pw(p: str) -> str:
    return bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()


def make_jwt(user_id: str, branch: Optional[str] = None, owner: bool = False) -> str:
    n = now_utc()
    claims = {"sub": user_id, "iat": n, "exp": n + timedelta(days=7), "typ": "access"}
    if owner:
        claims["owner"] = True
    if branch:
        claims["branch"] = branch
    return jwt.encode(claims, JWT_SECRET, algorithm="HS256")


def decode_token(request: Request) -> Optional[dict]:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    try:
        return jwt.decode(auth[7:], JWT_SECRET, algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return None


# ---- الفروع (بوابة المسؤول العام) ----
_branch_cache: dict = {}


async def get_branch(bid: str) -> Optional[dict]:
    hit = _branch_cache.get(bid)
    if hit and hit[0] > now_utc().timestamp():
        return hit[1]
    b = await hub_db.branches.find_one({"id": bid}, {"_id": 0})
    _branch_cache[bid] = (now_utc().timestamp() + 60, b)
    return b


def forget_branch(bid: str) -> None:
    _branch_cache.pop(bid, None)


async def resolve_branch(request: Request) -> None:
    """يحدّد فرع الطلب: مستخدم الفرع من الـJWT، والمسؤول العام من ترويسة X-Branch.
    رموز Google والرموز القديمة (بلا فرع) تُوجَّه إلى الفرع الأول (main)."""
    payload = decode_token(request)
    if payload and payload.get("owner"):
        bid = request.headers.get("X-Branch")
        if not bid:
            return
    else:
        bid = (payload or {}).get("branch") or "main"
    b = await get_branch(bid)
    is_owner = bool(payload and payload.get("owner"))
    if not b or (not b.get("active", True) and not is_owner):   # المسؤول العام يدخل الفروع المعطّلة لتعديلها
        raise HTTPException(403, "هذا الفرع غير متاح")
    _branch_db.set(b["db_name"])


async def branch_activity() -> str:
    """نشاط الفرع الحالي (workshop | commercial | …)؛ عليه تتوقف التسميات والأنظمة الخاصة بفرع دون غيره."""
    b = await hub_db.branches.find_one({"db_name": _branch_db.get()}, {"_id": 0, "activity": 1})
    return (b or {}).get("activity") or "other"


async def workshop_only() -> None:
    if await branch_activity() != "workshop":
        raise HTTPException(403, "نظام منح ورشة الزجاج غير متاح في هذا الفرع")


# ---- الصلاحيات القابلة للتعديل (للمراقب والعامل) ----
DEFAULT_PERMS = {
    "inspector": {
        "view_sheet": True, "view_amounts": False, "view_turnover": False, "view_base": False,
        "edit_base": False, "edit_turnover": False, "view_violations": True, "edit_violations": True,
        "enter_losses": True, "view_contacts": False, "view_announcements": True, "send_announcements": False,
        "handle_requests": True, "decide_requests": True, "use_messages": True,
    },
    "employee": {"view_amounts": True, "view_base": True, "view_violations": True, "view_announcements": True,
                 "send_requests": True, "use_messages": True},
}
PERM_SCHEMA = [
    {"role": "inspector", "key": "view_sheet", "label": "رؤية جدول الأداء (النتائج)"},
    {"role": "inspector", "key": "view_amounts", "label": "رؤية مبالغ المنح بالدينار"},
    {"role": "inspector", "key": "view_turnover", "label": "رؤية رقم أعمال الشركة المحصَّل"},
    {"role": "inspector", "key": "view_base", "label": "رؤية أساس العمولة لكل عامل (رقم الأعمال/المسترد/الأمتار)"},
    {"role": "inspector", "key": "edit_base", "label": "تعديل أساس العمولة"},
    {"role": "inspector", "key": "edit_turnover", "label": "تعديل رقم أعمال الشركة"},
    {"role": "inspector", "key": "view_violations", "label": "رؤية سجل المخالفات"},
    {"role": "inspector", "key": "edit_violations", "label": "تسجيل المخالفات والتفتيشات"},
    {"role": "inspector", "key": "enter_losses", "label": "تسجيل مبالغ الخسائر"},
    {"role": "inspector", "key": "view_contacts", "label": "رؤية الهواتف والرواتب"},
    {"role": "inspector", "key": "view_announcements", "label": "رؤية الإعلانات"},
    {"role": "inspector", "key": "send_announcements", "label": "إرسال الإعلانات"},
    {"role": "inspector", "key": "handle_requests", "label": "الرد على الطلبات الموجّهة إليه وإصدار الاستفسارات الكتابية"},
    {"role": "inspector", "key": "decide_requests", "label": "الموافقة على الطلبات أو رفضها (إذن خروج، غياب، مواد)"},
    {"role": "inspector", "key": "use_messages", "label": "المراسلة مع العمال والمسيّر"},
    {"role": "employee", "key": "view_amounts", "label": "رؤية مبلغ منحته بالدينار"},
    {"role": "employee", "key": "view_base", "label": "رؤية رقم أعماله المحقق (أساس عمولته)"},
    {"role": "employee", "key": "view_violations", "label": "رؤية مخالفاته وتفاصيل مؤشراته"},
    {"role": "employee", "key": "view_announcements", "label": "رؤية الإعلانات"},
    {"role": "employee", "key": "send_requests", "label": "تقديم الطلبات والنماذج (شكوى، إذن، تبرير، مواد)"},
    {"role": "employee", "key": "use_messages", "label": "المراسلة مع المسؤول المباشر والمسيّر"},
]


async def get_perms() -> dict:
    d = await db.settings.find_one({"id": "permissions"}, {"_id": 0}) or {}
    out = {}
    for role, defaults in DEFAULT_PERMS.items():
        out[role] = {k: bool((d.get(role) or {}).get(k, v)) for k, v in defaults.items()}
    return out


async def perms_for(user: dict) -> dict:
    if user["role"] == "admin":
        return {k: True for k in DEFAULT_PERMS["inspector"]}
    if user["role"] == "owner":
        return {}
    return (await get_perms()).get(user["role"], {})


async def require(user: dict, key: str) -> None:
    if user["role"] == "admin":
        return
    if not (await perms_for(user)).get(key):
        raise HTTPException(403, "لا تملك هذه الصلاحية")


async def user_payload(u: dict) -> dict:
    out = public_user(u)
    out["perms"] = await perms_for(u)
    if u.get("is_owner"):
        out["is_owner"] = True
    bid = _branch_db.get()
    if bid:
        b = await hub_db.branches.find_one({"db_name": bid}, {"_id": 0, "id": 1, "name": 1, "activity": 1})
        out["branch"] = b
    return out


def public_user(u: dict) -> dict:
    return {k: u.get(k) for k in ("id", "email", "name", "role", "employee_id", "picture")}


async def account_disabled(u: dict) -> bool:
    """حساب موظف مؤرشف (عاملًا كان أو مراقبًا): لا دخول ولا إشعارات ولا مراسلة."""
    if u.get("role") not in ("employee", "inspector") or not u.get("employee_id"):
        return False
    emp = await db.employees.find_one({"id": u["employee_id"]}, {"_id": 0, "status": 1})
    return bool(emp and emp.get("status", "active") != "active")


async def current_user(request: Request) -> dict:
    payload = decode_token(request)
    if payload and payload.get("owner"):
        owner = await hub_db.owners.find_one({"id": payload.get("sub")}, {"_id": 0})
        if not owner:
            raise HTTPException(401, "المستخدم غير موجود")
        # داخل فرع محدّد يعمل المسؤول العام بصلاحيات مسيّر ذلك الفرع
        return {**owner, "role": "admin" if _branch_db.get() else "owner", "is_owner": True}
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "غير مصرح")
    token = auth[7:]
    user_id = (payload or {}).get("sub")
    if not user_id:
        s = await db.user_sessions.find_one({"session_token": token}, {"_id": 0})
        if s:
            exp = s["expires_at"]
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp > now_utc():
                user_id = s["user_id"]
    if not user_id:
        raise HTTPException(401, "انتهت الجلسة")
    user = await db.users.find_one({"id": user_id}, {"_id": 0})
    if not user:
        raise HTTPException(401, "المستخدم غير موجود")
    if await account_disabled(user):
        raise HTTPException(401, "الحساب معطل")
    return user


async def admin_only(user=Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "صلاحيات غير كافية")
    return user


async def staff_only(user=Depends(current_user)) -> dict:
    """المسير أو المراقب."""
    if user["role"] not in ("admin", "inspector"):
        raise HTTPException(403, "صلاحيات غير كافية")
    return user


async def owner_only(request: Request) -> dict:
    payload = decode_token(request)
    if not payload or not payload.get("owner"):
        raise HTTPException(403, "للمسؤول العام فقط")
    owner = await hub_db.owners.find_one({"id": payload.get("sub")}, {"_id": 0})
    if not owner:
        raise HTTPException(401, "المستخدم غير موجود")
    return {**owner, "role": "owner", "is_owner": True}


@api.post("/auth/login")
async def login(data: LoginIn):
    email = data.email.strip().lower()

    def good(u):
        return bool(u and u.get("password_hash") and bcrypt.checkpw(data.password.encode(), u["password_hash"].encode()))

    owner = await hub_db.owners.find_one({"email": email}, {"_id": 0})
    if good(owner):
        u = {**owner, "role": "owner", "is_owner": True}
        return {"token": make_jwt(owner["id"], owner=True), "user": {**public_user(u), "perms": {}, "is_owner": True}}
    branches = await hub_db.branches.find({"active": {"$ne": False}}, {"_id": 0}).sort("created_at", 1).to_list(200)
    disabled = False
    for b in branches:
        with use_branch(b["db_name"]):
            user = await db.users.find_one({"email": email}, {"_id": 0})
            if good(user):
                if await account_disabled(user):
                    disabled = True
                    continue
                return {"token": make_jwt(user["id"], branch=b["id"]), "user": await user_payload(user)}
    raise HTTPException(401, "الحساب معطل" if disabled else "البريد الإلكتروني أو كلمة المرور غير صحيحة")


@api.post("/auth/session")
async def google_session(data: SessionIn):
    if os.environ.get("ALLOW_GOOGLE_LOGIN") != "1":
        raise HTTPException(403, "الدخول عبر Google معطَّل؛ استعمل البريد وكلمة المرور")
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(EMERGENT_SESSION_URL, headers={"X-Session-ID": data.session_id})
    if r.status_code != 200:
        raise HTTPException(401, "فشل تسجيل الدخول عبر Google")
    info = r.json()
    email = info["email"].strip().lower()
    with use_branch(MAIN_DB_NAME):
        user = await db.users.find_one({"email": email}, {"_id": 0})
        if not user:
            emp = await db.employees.find_one({"email": email}, {"_id": 0, "id": 1})
            user = {"id": new_id(), "email": email, "name": info.get("name") or email, "role": "employee",
                    "employee_id": emp["id"] if emp else None, "picture": info.get("picture"), "created_at": now_utc()}
            await db.users.insert_one(dict(user))
        else:
            await db.users.update_one({"id": user["id"]}, {"$set": {"picture": info.get("picture")}})
        token = info["session_token"]
        await db.user_sessions.update_one({"session_token": token}, {"$set": {
            "session_token": token, "user_id": user["id"], "expires_at": now_utc() + timedelta(days=7), "created_at": now_utc()}}, upsert=True)
        return {"session_token": token, "user": await user_payload(user)}


@api.get("/auth/me")
async def me(user=Depends(current_user)):
    return await user_payload(user)


class ProfileIn(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    current_password: Optional[str] = None
    new_password: Optional[str] = None


async def email_taken_elsewhere(email: str, user_id: str) -> bool:
    """البريد يحدّد الفرع عند الدخول: يجب ألا يتكرر بين المسؤولين العامين وكل الفروع."""
    if await hub_db.owners.find_one({"email": email}, {"_id": 1}):
        return True
    for b in await hub_db.branches.find({}, {"_id": 0}).to_list(200):
        with use_branch(b["db_name"]):
            if await db.users.find_one({"email": email, "id": {"$ne": user_id}}, {"_id": 1}):
                return True
    return False


@api.put("/me/profile")
async def update_my_profile(data: ProfileIn, user=Depends(current_user)):
    """الموظف/المراقب يغيّر اسمه وبريد (اسم) دخوله وكلمة مروره. تغيير البريد أو كلمة المرور يتطلب كلمة المرور الحالية."""
    if user["role"] not in ("employee", "inspector") or user.get("is_owner"):
        raise HTTPException(403, "حسابات المسيّر تُدار من الإعدادات")
    row = await db.users.find_one({"id": user["id"]}, {"_id": 0})
    upd: dict = {}
    if data.name is not None and data.name.strip() != (row.get("name") or ""):
        if len(data.name.strip()) < 2:
            raise HTTPException(400, "الاسم قصير جدًا")
        upd["name"] = data.name.strip()
    new_email = data.email.strip().lower() if data.email is not None else None
    email_changes = new_email is not None and new_email != row["email"]
    pw_changes = bool(data.new_password)
    if email_changes or pw_changes:
        cur = data.current_password or ""
        if not (row.get("password_hash") and bcrypt.checkpw(cur.encode(), row["password_hash"].encode())):
            raise HTTPException(400, "كلمة المرور الحالية غير صحيحة")
    if email_changes:
        if len(new_email) < 3 or " " in new_email:
            raise HTTPException(400, "بريد أو اسم الدخول غير صالح")
        if await email_taken_elsewhere(new_email, user["id"]):
            raise HTTPException(400, "هذا البريد/الاسم مستخدم من حساب آخر")
        upd["email"] = new_email
    if pw_changes:
        if len(data.new_password) < 6:
            raise HTTPException(400, "كلمة المرور الجديدة قصيرة (6 أحرف على الأقل)")
        if data.new_password == data.current_password:
            raise HTTPException(400, "كلمة المرور الجديدة مطابقة للحالية")
        upd["password_hash"] = hash_pw(data.new_password)
    if not upd:
        raise HTTPException(400, "لا يوجد تغيير")
    await db.users.update_one({"id": user["id"]}, {"$set": upd})
    if user.get("employee_id"):
        eu = {}
        if "name" in upd:
            eu["full_name"] = upd["name"]
        if "email" in upd:
            eu["email"] = upd["email"]
        if eu:
            await db.employees.update_one({"id": user["employee_id"]}, {"$set": eu})
    return await user_payload({**row, **upd})


@api.post("/auth/logout")
async def logout(request: Request):
    token = request.headers.get("Authorization", "")[7:]
    if token and _branch_db.get():
        await db.user_sessions.delete_one({"session_token": token})
    return {"ok": True}


# ---- الصلاحيات ----
@api.get("/permissions")
async def get_permissions(_=Depends(admin_only)):
    return {"perms": await get_perms(), "schema": PERM_SCHEMA}


class PermsIn(BaseModel):
    inspector: dict[str, bool] = {}
    employee: dict[str, bool] = {}


@api.put("/permissions")
async def put_permissions(data: PermsIn, _=Depends(admin_only)):
    doc = {role: {k: bool(v) for k, v in vals.items() if k in DEFAULT_PERMS[role]}
           for role, vals in (("inspector", data.inspector), ("employee", data.employee))}
    await db.settings.update_one({"id": "permissions"}, {"$set": {"id": "permissions", **doc}}, upsert=True)
    return {"perms": await get_perms(), "schema": PERM_SCHEMA}

# ------------------------------- Settings ---------------------------------


async def get_settings_doc() -> dict:
    s = await db.settings.find_one({"id": "global"}, {"_id": 0})
    return {**DEFAULT_SETTINGS, **(s or {})}


@api.get("/settings")
async def get_settings(_=Depends(current_user)):
    return await get_settings_doc()


@api.put("/settings")
async def put_settings(data: SettingsIn, _=Depends(admin_only)):
    doc = {"id": "global", **data.model_dump()}
    await db.settings.update_one({"id": "global"}, {"$set": doc}, upsert=True)
    return doc

# ------------------------------- Positions --------------------------------


def check_weights(kpis: List[KPI]):
    if kpis and abs(sum(k.weight for k in kpis) - 100) > 0.01:
        raise HTTPException(400, "يجب أن يكون مجموع أوزان المؤشرات 100%")


@api.get("/positions")
async def list_positions(_=Depends(current_user)):
    return await db.positions.find({}, {"_id": 0}).sort("name", 1).to_list(500)


@api.post("/positions")
async def create_position(data: PositionIn, _=Depends(admin_only)):
    check_weights(data.kpis)
    doc = {"id": new_id(), **data.model_dump()}
    await db.positions.insert_one(dict(doc))
    return doc


@api.put("/positions/{pid}")
async def update_position(pid: str, data: PositionIn, _=Depends(admin_only)):
    check_weights(data.kpis)
    res = await db.positions.update_one({"id": pid}, {"$set": data.model_dump()})
    if not res.matched_count:
        raise HTTPException(404, "المنصب غير موجود")
    return {"id": pid, **data.model_dump()}


@api.delete("/positions/{pid}")
async def delete_position(pid: str, _=Depends(admin_only)):
    if await db.employees.count_documents({"position_id": pid}):
        raise HTTPException(400, "لا يمكن حذف منصب مرتبط بموظفين")
    await db.positions.delete_one({"id": pid})
    return {"ok": True}

# ------------------------------- Employees --------------------------------


def employee_out(e: dict, positions: dict) -> dict:
    return {"id": e["id"], "full_name": e["full_name"], "phone": dec(e.get("phone_enc")), "email": e.get("email"),
            "position_id": e["position_id"], "position_name": positions.get(e["position_id"], {}).get("name", "—"),
            "hire_date": e.get("hire_date", ""), "base_salary": float(dec(e.get("base_salary_enc")) or 0),
            "status": e.get("status", "active"), "perf_type": e.get("perf_type", "pool"), "post_weight": e.get("post_weight"), "bonus_role": e.get("bonus_role"),
            "supervisor": bool(e.get("supervisor")), "supervise_employees": e.get("supervise_employees") or [],
            "show_bonus_amount": bool(e.get("show_bonus_amount"))}


async def positions_map() -> dict:
    return {p["id"]: p for p in await db.positions.find({}, {"_id": 0}).to_list(500)}


async def sync_employee_user(emp_id: str, name: str, email: Optional[str], password: Optional[str],
                             supervisor: bool = False, scope: Optional[List[str]] = None):
    """حساب دخول الموظف. إن كان `supervisor` فالحساب بصلاحية «مراقب» محصورة في مناصب `scope`."""
    if not email:
        if supervisor:
            raise HTTPException(400, "أدخل البريد الإلكتروني وكلمة المرور لمنح صلاحية المراقب")
        return
    email = email.strip().lower()
    other = await db.users.find_one({"email": email}, {"_id": 0})
    if other and other.get("employee_id") not in (None, emp_id):
        raise HTTPException(400, "البريد الإلكتروني مستخدم لموظف آخر")
    if other and other["role"] == "admin":
        raise HTTPException(400, "البريد الإلكتروني مستخدم لحساب المسير")
    if supervisor and not other and not password:
        raise HTTPException(400, "أدخل كلمة مرور لحساب المراقب")
    await db.users.update_many({"employee_id": emp_id, "email": {"$ne": email}}, {"$set": {"employee_id": None}})
    upd = {"email": email, "name": name, "role": "inspector" if supervisor else "employee", "employee_id": emp_id,
           "scope_employees": list(scope or []) if supervisor else None, "scope_positions": None}
    if password:
        if len(password) < 6:
            raise HTTPException(400, "كلمة المرور قصيرة جداً (6 أحرف على الأقل)")
        upd["password_hash"] = hash_pw(password)
    await db.users.update_one({"email": email}, {"$set": upd, "$setOnInsert": {"id": new_id(), "created_at": now_utc()}}, upsert=True)


async def clean_scope(emp_id: str, supervisor: bool, wanted: Optional[List[str]]) -> List[str]:
    """العمال التابعون للمراقب: موظفون موجودون، ولا يراقب نفسه (يقيّمه المسير)."""
    if not supervisor:
        return []
    known = {e["id"] for e in await db.employees.find({}, {"_id": 0, "id": 1}).to_list(5000)}
    return [x for x in dict.fromkeys(wanted or []) if x in known and x != emp_id]


async def scope_of(user: dict) -> Optional[set]:
    """معرّفات العمال الذين يراقبهم المستخدم؛ None = بلا قيد (المسير، أو مراقب قديم غير مقيَّد)."""
    if user["role"] != "inspector":
        return None
    if user.get("scope_employees") is not None:
        return set(user["scope_employees"]) - {user.get("employee_id")}
    if user.get("scope_positions") is not None:  # حسابات قديمة مقيَّدة بمناصب
        if "_scope" not in user:
            emps = await db.employees.find({"position_id": {"$in": user["scope_positions"]}}, {"_id": 0, "id": 1}).to_list(5000)
            user["_scope"] = {e["id"] for e in emps} - {user.get("employee_id")}
        return user["_scope"]
    return None


async def in_scope(user: dict, emp_id: str) -> bool:
    sc = await scope_of(user)
    return sc is None or emp_id in sc


async def set_supervisors(eid: str, supervisor_ids: List[str]):
    """يضيف الموظف إلى نطاق المراقبين المحدَّدين ويُخرجه من نطاق غيرهم (نطاق المراقب قائمة صريحة بالأسماء)."""
    want = set(supervisor_ids or [])
    for sup in await db.employees.find({"supervisor": True}, {"_id": 0, "id": 1, "supervise_employees": 1}).to_list(500):
        if sup["id"] == eid:
            continue
        cur = list(sup.get("supervise_employees") or [])
        new = list(dict.fromkeys(cur + [eid])) if sup["id"] in want else [x for x in cur if x != eid]
        if new != cur:
            await db.employees.update_one({"id": sup["id"]}, {"$set": {"supervise_employees": new}})
            await db.users.update_many({"employee_id": sup["id"], "role": "inspector"}, {"$set": {"scope_employees": new}})


@api.get("/employees")
async def list_employees(include_inactive: bool = True, user=Depends(staff_only)):
    q = {} if include_inactive else {"status": "active"}
    pm = await positions_map()
    emps = await db.employees.find(q, {"_id": 0}).sort("full_name", 1).to_list(2000)
    sc = await scope_of(user)
    if sc is not None:
        emps = [e for e in emps if e["id"] in sc]
    out = [employee_out(e, pm) for e in emps]
    if user["role"] != "admin" and not (await perms_for(user)).get("view_contacts"):  # المراقب لا يرى الرواتب ولا الهواتف
        for o in out:
            o["base_salary"], o["phone"] = 0, ""
    return out


@api.post("/employees")
async def create_employee(data: EmployeeIn, _=Depends(admin_only)):
    if not await db.positions.find_one({"id": data.position_id}):
        raise HTTPException(400, "المنصب غير موجود")
    eid = new_id()
    scope = await clean_scope(eid, data.supervisor, data.supervise_employees)
    await sync_employee_user(eid, data.full_name, data.email, data.password, data.supervisor, scope)
    doc = {"id": eid, "full_name": data.full_name, "phone_enc": enc(data.phone), "email": (data.email or "").strip().lower() or None,
           "position_id": data.position_id, "hire_date": data.hire_date, "base_salary_enc": enc(data.base_salary),
           "status": data.status, "perf_type": data.perf_type, "post_weight": data.post_weight, "created_at": now_utc(),
           "supervisor": data.supervisor, "supervise_employees": scope, "show_bonus_amount": bool(data.show_bonus_amount)}
    await db.employees.insert_one(dict(doc))
    if data.supervised_by is not None:
        await set_supervisors(eid, data.supervised_by)
    return employee_out(doc, await positions_map())


@api.put("/employees/{eid}")
async def update_employee(eid: str, data: EmployeeIn, _=Depends(admin_only)):
    if not await db.employees.find_one({"id": eid}):
        raise HTTPException(404, "الموظف غير موجود")
    scope = await clean_scope(eid, data.supervisor, data.supervise_employees)
    await sync_employee_user(eid, data.full_name, data.email, data.password, data.supervisor, scope)
    upd = {"full_name": data.full_name, "phone_enc": enc(data.phone), "email": (data.email or "").strip().lower() or None,
           "position_id": data.position_id, "hire_date": data.hire_date, "base_salary_enc": enc(data.base_salary), "status": data.status,
           "perf_type": data.perf_type, "post_weight": data.post_weight, "supervisor": data.supervisor, "supervise_employees": scope}
    if data.show_bonus_amount is not None:
        upd["show_bonus_amount"] = data.show_bonus_amount
    await db.employees.update_one({"id": eid}, {"$set": upd})
    if data.supervised_by is not None:
        await set_supervisors(eid, data.supervised_by)
    return employee_out(await db.employees.find_one({"id": eid}, {"_id": 0}), await positions_map())


@api.delete("/employees/{eid}")
async def delete_employee(eid: str, _=Depends(admin_only)):
    await db.employees.delete_one({"id": eid})
    await db.performance_entries.delete_many({"employee_id": eid})
    await db.infractions.delete_many({"employee_id": eid})
    await db.sheet_entries.delete_many({"employee_id": eid})
    await db.violation_entries.delete_many({"employee_id": eid})
    await db.violation_logs.delete_many({"employee_id": eid})
    await db.users.delete_many({"employee_id": eid, "role": {"$in": ["employee", "inspector"]}})
    return {"ok": True}

# ------------------------------- Infraction types -------------------------


@api.get("/infraction-types")
async def list_types(_=Depends(current_user)):
    return await db.infraction_types.find({}, {"_id": 0}).sort("name", 1).to_list(500)


@api.post("/infraction-types")
async def create_type(data: InfractionTypeIn, _=Depends(admin_only)):
    doc = {"id": new_id(), **data.model_dump()}
    await db.infraction_types.insert_one(dict(doc))
    return doc


@api.put("/infraction-types/{tid}")
async def update_type(tid: str, data: InfractionTypeIn, _=Depends(admin_only)):
    await db.infraction_types.update_one({"id": tid}, {"$set": data.model_dump()})
    return {"id": tid, **data.model_dump()}


@api.delete("/infraction-types/{tid}")
async def delete_type(tid: str, _=Depends(admin_only)):
    if await db.infractions.count_documents({"type_id": tid}):
        raise HTTPException(400, "هذه المخالفة مسجلة سابقاً، يمكنك إلغاء تفعيلها بدلاً من حذفها")
    await db.infraction_types.delete_one({"id": tid})
    return {"ok": True}

# ------------------------------- Daily data -------------------------------


@api.post("/performance/batch")
async def save_performance(data: PerfBatch, _=Depends(admin_only)):
    for v in data.values:
        await db.performance_entries.update_one(
            {"employee_id": data.employee_id, "date": data.date, "kpi_id": v.kpi_id},
            {"$set": {"target": v.target, "achieved": v.achieved, "updated_at": now_utc()},
             "$setOnInsert": {"id": new_id()}}, upsert=True)
    return {"ok": True, "count": len(data.values)}


@api.get("/performance")
async def get_performance(employee_id: str, date: str, _=Depends(admin_only)):
    return await db.performance_entries.find({"employee_id": employee_id, "date": date}, {"_id": 0, "updated_at": 0}).to_list(200)


@api.post("/infractions")
async def add_infraction(data: InfractionIn, _=Depends(admin_only)):
    doc = {**data.model_dump(), "created_at": now_utc()}
    await db.infractions.update_one({"id": data.id}, {"$setOnInsert": doc}, upsert=True)
    return data.model_dump()


@api.delete("/infractions/{iid}")
async def delete_infraction(iid: str, _=Depends(admin_only)):
    await db.infractions.delete_one({"id": iid})
    return {"ok": True}


@api.get("/infractions")
async def list_infractions(month: Optional[str] = None, date: Optional[str] = None, employee_id: Optional[str] = None, _=Depends(admin_only)):
    q: dict = {}
    if date:
        q["date"] = date
    elif month:
        q["date"] = {"$regex": f"^{month}"}
    if employee_id:
        q["employee_id"] = employee_id
    return await db.infractions.find(q, {"_id": 0, "created_at": 0}).sort("date", -1).to_list(2000)

# ------------------------------- Calculation engine -----------------------


def calc_employee(emp: dict, pos: dict, s: dict, entries: list, infs: list, types: dict) -> dict:
    max_ratio = s["max_ratio"] / 100
    kpis = pos.get("kpis", []) if pos else []
    kpi_rows, score = [], 0.0
    for k in kpis:
        es = [e for e in entries if e["kpi_id"] == k["id"]]
        t = sum(e["target"] for e in es)
        a = sum(e["achieved"] for e in es)
        ratio = min(a / t, max_ratio) if t > 0 else 0.0
        weighted = ratio * k["weight"]
        score += weighted
        kpi_rows.append({"kpi_id": k["id"], "name": k["name"], "unit": k.get("unit", ""), "weight": k["weight"],
                         "target": round(t, 2), "achieved": round(a, 2), "ratio": round(ratio * 100, 1), "weighted": round(weighted, 2)})
    # daily score series
    days = sorted({e["date"] for e in entries})
    daily = []
    for d in days:
        ds = 0.0
        for k in kpis:
            es = [e for e in entries if e["kpi_id"] == k["id"] and e["date"] == d]
            t = sum(e["target"] for e in es)
            a = sum(e["achieved"] for e in es)
            ds += (min(a / t, max_ratio) if t > 0 else 0) * k["weight"]
        daily.append({"date": d, "score": round(ds, 1)})

    inf_rows, pts_ded, pct_ded, amt_ded = [], 0.0, 0.0, 0.0
    for i in infs:
        ty = types.get(i["type_id"], {"name": "مخالفة محذوفة", "deduction_type": "points", "value": 0})
        if ty["deduction_type"] == "points":
            pts_ded += ty["value"]
        elif ty["deduction_type"] == "percent":
            pct_ded += ty["value"]
        else:
            amt_ded += ty["value"]
        inf_rows.append({"id": i["id"], "date": i["date"], "type_id": i["type_id"], "type_name": ty["name"],
                         "deduction_type": ty["deduction_type"], "value": ty["value"], "note": i.get("note", "")})

    effective = max(0.0, score - pts_ded)
    point_value = (pos or {}).get("point_value") or s["point_value"]
    base_salary = float(dec(emp.get("base_salary_enc")) or 0)
    if s["bonus_mode"] == "salary":
        gross = base_salary * s["salary_rate"] / 100 * effective / 100 * s["multiplier"]
    else:
        gross = effective * point_value * s["multiplier"]
    pct_amount = gross * min(pct_ded, 100) / 100
    net = max(0.0, gross - pct_amount - amt_ded)
    capped = bool(s["bonus_cap"] > 0 and net > s["bonus_cap"])
    if capped:
        net = s["bonus_cap"]
    eligible, reason = True, None
    if len(infs) > s["max_infractions"]:
        eligible, reason = False, f"تجاوز عدد المخالفات الحد المسموح ({s['max_infractions']})"
    elif score < s["min_score"]:
        eligible, reason = False, f"نسبة الأداء أقل من الحد الأدنى ({s['min_score']:g}%)"
    if not eligible:
        net = 0.0
    fund_share = net * s["fund_percent"] / 100
    return {
        "employee": {"id": emp["id"], "full_name": emp["full_name"], "position_name": (pos or {}).get("name", "—"),
                     "base_salary": base_salary, "status": emp.get("status", "active")},
        "kpis": kpi_rows, "daily": daily, "days_recorded": len(days),
        "score": round(score, 1), "points_deduction": pts_ded, "effective_score": round(effective, 1),
        "point_value": point_value, "multiplier": s["multiplier"], "bonus_mode": s["bonus_mode"],
        "gross_bonus": round(gross, 2), "percent_deduction": pct_ded, "percent_amount": round(pct_amount, 2),
        "amount_deduction": amt_ded, "infractions": inf_rows, "infractions_count": len(infs),
        "capped": capped, "eligible": eligible, "ineligible_reason": reason,
        "net_bonus": round(net, 2), "fund_share": round(fund_share, 2), "competitive_bonus": 0.0,
        "final_bonus": round(net - fund_share, 2),
    }


async def company_report(month: str, include_inactive: bool = False) -> dict:
    s = await get_settings_doc()
    pm = await positions_map()
    types = {t["id"]: t for t in await db.infraction_types.find({}, {"_id": 0}).to_list(500)}
    emps = await db.employees.find({} if include_inactive else {"status": "active"}, {"_id": 0}).to_list(2000)
    entries = await db.performance_entries.find({"date": {"$regex": f"^{month}"}}, {"_id": 0}).to_list(100000)
    infs = await db.infractions.find({"date": {"$regex": f"^{month}"}}, {"_id": 0}).to_list(100000)
    rows = [calc_employee(e, pm.get(e["position_id"]), s,
                          [x for x in entries if x["employee_id"] == e["id"]],
                          [x for x in infs if x["employee_id"] == e["id"]], types) for e in emps]
    fund_pool = round(sum(r["fund_share"] for r in rows), 2)
    comp_pool = round(fund_pool * s["competitive_percent"] / 100, 2)
    winners = sorted([r for r in rows if r["eligible"] and r["days_recorded"] > 0], key=lambda r: -r["score"])[: s["competitive_winners"]]
    if winners and comp_pool > 0:
        each = round(comp_pool / len(winners), 2)
        for w in winners:
            w["competitive_bonus"] = each
            w["final_bonus"] = round(w["final_bonus"] + each, 2)
    rows.sort(key=lambda r: -r["score"])
    return {
        "month": month, "settings": s, "employees": rows,
        "totals": {"employees": len(rows), "final_bonus": round(sum(r["final_bonus"] for r in rows), 2),
                   "avg_score": round(sum(r["score"] for r in rows) / len(rows), 1) if rows else 0,
                   "infractions": sum(r["infractions_count"] for r in rows), "fund_pool": fund_pool,
                   "competitive_pool": comp_pool, "recreation_fund": round(fund_pool - (comp_pool if winners else 0), 2),
                   "base_salaries": round(sum(r["employee"]["base_salary"] for r in rows), 2)},
    }


def current_month() -> str:
    return date_cls.today().strftime("%Y-%m")


@api.get("/reports/company")
async def report_company(month: Optional[str] = None, _=Depends(admin_only)):
    return await company_report(month or current_month())


async def employee_report(eid: str, month: str) -> dict:
    rep = await company_report(month, include_inactive=True)
    for r in rep["employees"]:
        if r["employee"]["id"] == eid:
            return {**r, "month": month, "currency": rep["settings"]["currency"]}
    raise HTTPException(404, "الموظف غير موجود")


@api.get("/reports/employee/{eid}")
async def report_employee(eid: str, month: Optional[str] = None, _=Depends(admin_only)):
    return await employee_report(eid, month or current_month())


@api.get("/me/report")
async def my_report(month: Optional[str] = None, user=Depends(current_user)):
    if not user.get("employee_id"):
        raise HTTPException(404, "حسابك غير مرتبط بملف موظف بعد")
    return await employee_report(user["employee_id"], month or current_month())

# ------------------------------- Monthly sheet (Excel model) --------------
MONTH_RE = r"^\d{4}-(0[1-9]|1[0-2])$"
DATE_RE = r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$"


class CommissionTypeIn(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=60)
    kind: Literal["rate", "pool"] = "rate"
    rate: float = Field(default=0, ge=0)
    share: float = Field(default=0, ge=0, le=1)
    base_label: str = ""
    unit: str = ""
    threshold: float = Field(default=0, ge=0)      # عتبة على الأساس (لكل موظف): العمولة على ما فوقها فقط
    rate2: float = Field(default=0, ge=0)          # نسبة الشريحة الثانية (اختياري)
    tier_cap: float = Field(default=0, ge=0)       # سقف الشريحة الأولى فوق العتبة (اختياري)
    daily: bool = False                            # الأساس إنتاج يومي: العتبة يومية والفارق فوقها يُجمع في الشهر


class ViolationTypeIn(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=60)
    impact: Literal["days", "hygiene", "respect", "none"] = "none"
    active: bool = True
    weight: Optional[float] = Field(default=None, ge=0)    # وزن المخالفة في نتيجة الأداء (نسبي)
    limit: Optional[float] = Field(default=None, ge=0)     # عدد المخالفات الذي يُسقط وزنها كاملًا


class SheetParamsIn(BaseModel):
    pass_threshold: float = Field(ge=0, le=1)
    w_hygiene: float = Field(ge=0)
    w_respect: float = Field(ge=0)
    loss_limit: float = Field(ge=0)
    w_loss: float = Field(ge=0)
    days_limit: float = Field(ge=0)
    w_days: float = Field(ge=0)
    fund_ratio: float = Field(ge=0, le=1)
    pool_rate: float = Field(ge=0, le=1)
    pool_threshold: float = Field(default=0, ge=0)   # عتبة رقم أعمال الفرع للمجمَّع الموزَّع بالوزن
    commission_types: Optional[List[CommissionTypeIn]] = None
    violation_types: Optional[List[ViolationTypeIn]] = None
    # حقول النسخة السابقة (تُقبل للتوافق فقط)
    rate_commercial: Optional[float] = None
    share_commercial: Optional[float] = None
    rate_finance: Optional[float] = None
    share_finance: Optional[float] = None
    price_meter: Optional[float] = None
    share_cutting: Optional[float] = None
    violation_map: Optional[dict[str, str]] = None


class SheetTurnoverIn(BaseModel):
    month: str = Field(pattern=MONTH_RE)
    turnover: Optional[float] = Field(default=None, ge=0)


class SheetEntryIn(BaseModel):
    month: str = Field(pattern=MONTH_RE)
    employee_id: str
    base: Optional[float] = Field(default=None, ge=0)              # رقم أعمال / مبالغ مستردة / أمتار … (يُدخله المسير)


class ViolationEntryIn(BaseModel):
    employee_id: str
    date: str = Field(pattern=DATE_RE)                              # تاريخ التفتيش/المتابعة — يمكن أكثر من تاريخ في الشهر
    counts: dict[str, int] = {}
    loss: float = Field(default=0, ge=0)                            # مبلغ الخسارة (دج) في هذا التفتيش — يدخل في مؤشر الخسائر
    note: str = ""


async def _types_in_use() -> set:
    return set(await db.employees.distinct("perf_type")) | set(await db.positions.distinct("perf_type"))


async def _default_types(legacy: list) -> list:
    """أنواع فرع لم يحفظ أنواعه بعد: قالب نشاطه هو، لا أنواع ورشة الزجاج (إلا ما كان مستعملًا فعلًا في موظف أو منصب)."""
    preset = ACTIVITIES.get(await branch_activity(), ACTIVITIES["other"])["types"]
    if preset is None:      # ورشة الزجاج: الأنواع الأصلية
        return legacy
    ids, used = {t["id"] for t in preset}, await _types_in_use()
    keep = [t for t in legacy if t["id"] in ids or t["id"] in used]
    have = {t["id"] for t in keep}
    return sheet.clean_commission_types([t for t in preset if t["id"] not in have] + keep)


async def sheet_params_doc() -> dict:
    d = await db.settings.find_one({"id": "sheet_params"}, {"_id": 0, "id": 0}) or {}
    p = sheet.merge_params(d)
    if not d.get("commission_types"):
        p["commission_types"] = await _default_types(p["commission_types"])
    vtypes = sheet.merge_violation_types(d.get("violation_types"), d.get("violation_map"))
    p["violation_types"] = sheet.effective_violation_types(vtypes, p)
    p["violation_map"] = sheet.impact_map(vtypes)
    return p


@api.get("/sheet/params")
async def get_sheet_params(user=Depends(staff_only)):
    return await sheet_params_doc()


@api.put("/sheet/params")
async def put_sheet_params(data: SheetParamsIn, _=Depends(admin_only)):
    doc = data.model_dump(exclude_none=True)
    doc.pop("violation_map", None)
    old = await db.settings.find_one({"id": "sheet_params"}, {"_id": 0}) or {}
    # لا تُفقد أنواعٌ سابقة مرتبطة ببيانات: الأنواع المحذوفة من القائمة تُحفظ معطَّلة
    if "violation_types" in doc:
        new_codes = {t["code"] for t in doc["violation_types"]}
        prev = sheet.merge_violation_types(old.get("violation_types"), old.get("violation_map"))
        doc["violation_types"] = doc["violation_types"] + [{**t, "active": False} for t in prev if t["code"] not in new_codes]
        doc["violation_types"] = sheet.clean_violation_types(doc["violation_types"])
    if "commission_types" in doc:
        doc["commission_types"] = sheet.clean_commission_types(doc["commission_types"])
        keep = {t["id"] for t in doc["commission_types"]}
        prev_ids = {t["id"] for t in (await sheet_params_doc())["commission_types"]}
        gone = prev_ids - keep
        if gone and (await db.employees.count_documents({"perf_type": {"$in": list(gone)}}) or await db.positions.count_documents({"perf_type": {"$in": list(gone)}})):
            raise HTTPException(400, "لا يمكن حذف نوع عمولة مستعمل في موظفين أو مناصب — غيّر نوعهم أولًا")
    await db.settings.update_one({"id": "sheet_params"}, {"$set": {"id": "sheet_params", **doc}}, upsert=True)
    return await sheet_params_doc()


async def month_violations(month: str) -> dict:
    """مجاميع الشهر لكل موظف من كل التفتيشات: {employee_id: {counts, loss, dates}}"""
    out: dict = {}
    for x in await db.violation_logs.find({"month": month}, {"_id": 0}).sort("date", 1).to_list(20000):
        o = out.setdefault(x["employee_id"], {"counts": {}, "loss": 0.0, "dates": []})
        for c, n in (x.get("counts") or {}).items():
            o["counts"][c] = o["counts"].get(c, 0) + int(n)
        o["loss"] += float(x.get("loss") or 0)
        o["dates"].append(x["date"])
    return out


async def month_output(month: str) -> dict:
    """{employee_id: {date: qty}} للإنتاج اليومي في الشهر."""
    out: dict = {}
    for x in await db.daily_output.find({"month": month}, {"_id": 0}).to_list(50000):
        out.setdefault(x["employee_id"], {})[x["date"]] = float(x.get("qty") or 0)
    return out


class OutputEntryIn(BaseModel):
    employee_id: str
    date: str = Field(pattern=DATE_RE)
    qty: float = Field(default=0, ge=0)


@api.put("/output/entry")
async def put_output_entry(data: OutputEntryIn, user=Depends(staff_only)):
    await require(user, "edit_violations")
    if not await db.employees.find_one({"id": data.employee_id}, {"_id": 1}) or not await in_scope(user, data.employee_id):
        raise HTTPException(404, "الموظف غير موجود")
    await month_guard(data.date[:7], user)
    key = {"employee_id": data.employee_id, "date": data.date}
    if not data.qty:
        await db.daily_output.delete_one(key)
    else:
        await db.daily_output.update_one(key, {"$set": {**key, "month": data.date[:7], "qty": data.qty, "by": user.get("name"), "updated_at": now_utc()}}, upsert=True)
    return {"ok": True}


async def build_sheet_live(month: str, only_employee: Optional[str] = None) -> dict:
    params = await sheet_params_doc()
    m = await db.sheet_months.find_one({"month": month}, {"_id": 0})
    turnover = (m or {}).get("turnover")
    emps = await db.employees.find({"$or": [{"status": "active"}, {"id": only_employee}]} if only_employee else {"status": "active"}, {"_id": 0}).sort("created_at", 1).to_list(2000)
    entries = {x["employee_id"]: x for x in await db.sheet_entries.find({"month": month}, {"_id": 0}).to_list(2000)}
    vio = await month_violations(month)
    tmap = sheet.type_map(params)
    outs = await month_output(month)
    rows_in = []
    for e in emps:
        x = dict(entries.get(e["id"], {}))
        t = tmap.get(e.get("perf_type", "pool"))
        if t and t["kind"] == "rate" and t.get("daily"):
            x["base"] = sheet.daily_excess(outs.get(e["id"], {}).values(), t)   # مجموع الفارق فوق العتبة اليومية
        v = vio.get(e["id"], {"counts": {}, "loss": 0.0, "dates": []})
        auto = sheet.derive_inputs(params["violation_map"], v["counts"])  # الهندام/الاحترام/الأيام تُحسب تلقائيًا من سجل المخالفات
        rows_in.append({"id": e["id"], "name": e["full_name"], "perf_type": e.get("perf_type", "pool"),
                        "post_weight": e.get("post_weight"), "hygiene": auto["hygiene"], "respect": auto["respect"],
                        "losses": v["loss"], "days": auto["days"], "base": x.get("base"), "hits": auto["hits"],
                        "vio_items": sheet.vio_items(params["violation_types"], v["counts"]),
                        "violations": sum(int(n) for n in v["counts"].values()), "inspections": len(v["dates"]),
                        "supervisor": bool(e.get("supervisor"))})
    res = sheet.calc_sheet(params, turnover, rows_in)
    res["month"], res["turnover"] = month, turnover
    res["violation_types"] = params["violation_types"]
    return res


# ------------------------------- إغلاق الأشهر ------------------------------
# month_closures {month, status: closed|reopened, closed_at, closed_by, sheet: لقطة الحساب وقت الإغلاق, events:[{at,by,action}]}
# يُغلق كل شهر منتهٍ تلقائيًا (لقطة ثابتة لنتائجه ومعاملاته)، ولا يفتحه ولا يعدّله إلا المسيّر.
async def close_month(month: str, by: str = "تلقائي") -> dict:
    res = await build_sheet_live(month)
    now = now_utc()
    old = await db.month_closures.find_one({"month": month}, {"_id": 0}) or {}
    ev = (old.get("events") or []) + [{"at": now, "by": by, "action": "close"}]
    doc = {"month": month, "status": "closed", "closed_at": now, "closed_by": by, "sheet": res, "events": ev}
    await db.month_closures.update_one({"month": month}, {"$set": doc}, upsert=True)
    return doc


async def month_state(month: str) -> dict:
    """يُغلق الشهر المنتهي تلقائيًا عند أول قراءة أو كتابة إن لم يُغلق بعد."""
    if month >= current_month():
        return {"status": "open"}
    cl = await db.month_closures.find_one({"month": month}, {"_id": 0})
    if not cl:
        cl = await close_month(month)
    return cl


async def month_guard(month: str, user: dict) -> None:
    st = await month_state(month)
    if st.get("status") != "closed":
        return
    if user["role"] == "admin":
        raise HTTPException(409, "هذا الشهر مغلق — افتحه للتعديل أولًا من زر «فتح الشهر»")
    raise HTTPException(403, "هذا الشهر مغلق، ولا يعدّله إلا المسيّر")


def _closed_info(cl: Optional[dict]) -> Optional[dict]:
    if not cl or cl.get("status") not in ("closed", "reopened"):
        return None
    return {"status": cl["status"], "closed_at": _iso(cl.get("closed_at")), "reopened_by": cl.get("reopened_by"), "reopened_at": _iso(cl.get("reopened_at"))}


async def build_sheet(month: str, only_employee: Optional[str] = None) -> dict:
    cl = await month_state(month)
    if cl.get("status") == "closed" and cl.get("sheet"):
        res = dict(cl["sheet"])
        if not only_employee or any(r["id"] == only_employee for r in res["rows"]):
            res["closed"] = _closed_info(cl)
            return res
    res = await build_sheet_live(month, only_employee)
    res["closed"] = _closed_info(cl)
    return res


async def close_past_months() -> None:
    cur, months = current_month(), set()
    for col in ("violation_logs", "sheet_months", "sheet_entries", "daily_output"):
        months |= {m for m in await db[col].distinct("month") if isinstance(m, str) and len(m) == 7}
    for m in sorted(months):
        if m < cur and not await db.month_closures.find_one({"month": m}, {"_id": 1}):
            await close_month(m)


async def auto_close_loop() -> None:
    while True:
        try:
            names = {MAIN_DB_NAME} | {b["db_name"] for b in await hub_db.branches.find({}, {"_id": 0}).to_list(500) if b.get("db_name")}
            for name in names:
                with use_branch(name):
                    await close_past_months()
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception("auto close months failed")
        await asyncio.sleep(3600)


@api.get("/months/{month}/status")
async def month_status(month: str, user=Depends(current_user)):
    if not re.match(MONTH_RE, month):
        raise HTTPException(400, "شهر غير صالح")
    cl = await month_state(month)
    return {"month": month, "closed": cl.get("status") == "closed", **(_closed_info(cl) or {"status": "open"})}


@api.post("/months/{month}/reopen")
async def month_reopen(month: str, user=Depends(admin_only)):
    cl = await month_state(month)
    if cl.get("status") != "closed":
        raise HTTPException(400, "الشهر غير مغلق")
    now = now_utc()
    await db.month_closures.update_one({"month": month}, {"$set": {"status": "reopened", "reopened_by": user.get("name") or "", "reopened_at": now},
                                                          "$push": {"events": {"at": now, "by": user.get("name") or "", "action": "reopen"}}})
    return {"month": month, "status": "reopened"}


@api.post("/months/{month}/close")
async def month_close(month: str, user=Depends(admin_only)):
    if not re.match(MONTH_RE, month) or month >= current_month():
        raise HTTPException(400, "لا يُغلق إلا شهر منتهٍ")
    await close_month(month, user.get("name") or "المسيّر")
    return {"month": month, "status": "closed"}


def sheet_headline(res: dict) -> dict:
    qs = [r["q"] for r in res["rows"] if r["q"] is not None]
    ranked = sorted((r for r in res["rows"] if r["q"] is not None), key=lambda r: r["q"])
    return {"employees": len(res["rows"]), "turnover": res["turnover"], "pool": res["pool"],
            "gross": res["totals"]["gross"], "payable": res["totals"]["payable"], "gap": res["totals"]["gap"],
            "fund": res["totals"]["fund"], "avg_q": (sum(qs) / len(qs)) if qs else None,
            "best": {"name": ranked[-1]["name"], "q": ranked[-1]["q"]} if ranked else None,
            "worst": {"name": ranked[0]["name"], "q": ranked[0]["q"]} if ranked else None,
            "violations": sum(r["violations"] for r in res["rows"]), "losses": sum(r["losses"] or 0 for r in res["rows"])}


def mask_sheet(res: dict, perms: dict) -> dict:
    """يُخفي ما لا يملك المراقب صلاحية رؤيته."""
    if not perms.get("view_amounts"):
        for r in res["rows"]:
            for k in ("s", "t", "u"):
                r[k] = None
        res["totals"] = None
    if not perms.get("view_turnover"):
        res["turnover"], res["pool"] = None, None
    if not perms.get("view_base"):
        for r in res["rows"]:
            r["base"] = None
    return res


@api.get("/sheet")
async def get_sheet(month: Optional[str] = None, user=Depends(staff_only)):
    res = await build_sheet(month or current_month())
    if user["role"] != "admin":
        perms = await perms_for(user)
        if not perms.get("view_sheet"):
            raise HTTPException(403, "لا تملك هذه الصلاحية")
        sc = await scope_of(user)
        if sc is not None:  # مراقب فريق: يرى فريقه فقط، ولا أرقام الشركة الإجمالية
            res["rows"] = [r for r in res["rows"] if r["id"] in sc]
            res["totals"], res["turnover"], res["pool"] = None, None, None
            perms = {**perms, "view_amounts": perms.get("view_amounts")}
        mask_sheet(res, perms)
    return res


@api.put("/sheet/turnover")
async def put_sheet_turnover(data: SheetTurnoverIn, user=Depends(staff_only)):
    await require(user, "edit_turnover")
    if await scope_of(user) is not None:
        raise HTTPException(403, "رقم أعمال الشركة للمسير فقط")
    await month_guard(data.month, user)
    await db.sheet_months.update_one({"month": data.month}, {"$set": {"month": data.month, "turnover": data.turnover}}, upsert=True)
    return {"month": data.month, "turnover": data.turnover}


@api.put("/sheet/entry")
async def put_sheet_entry(data: SheetEntryIn, user=Depends(staff_only)):
    await require(user, "edit_base")
    emp = await db.employees.find_one({"id": data.employee_id}, {"_id": 0, "perf_type": 1})
    if not emp or not await in_scope(user, data.employee_id):
        raise HTTPException(404, "الموظف غير موجود")
    await month_guard(data.month, user)
    params = await sheet_params_doc()
    kind = sheet.type_map(params).get(emp.get("perf_type", "pool"), {}).get("kind", "pool")
    base = data.base if kind == "rate" else None  # العامل المجمَّع لا أساس عمولة له
    await db.sheet_entries.update_one({"employee_id": data.employee_id, "month": data.month},
                                      {"$set": {"employee_id": data.employee_id, "month": data.month, "base": base, "updated_at": now_utc()}}, upsert=True)
    return {"ok": True}


# ------------------------------- نظام المنح المعتمد (v2) -------------------
class BonusParamsIn(BaseModel):
    params: dict[str, float] = {}


class BonusInputsIn(BaseModel):
    month: str = Field(pattern=MONTH_RE)
    turnover_excess: Optional[float] = Field(default=None, ge=0)   # صافي رقم أعمال الورشة فوق 15 م دج؛ إن تُرك فارغًا يُحسب من رقم أعمال جدول الأداء
    m2_cut: float = Field(default=0, ge=0)                         # الأمتار المربعة المقطوعة في الشهر
    glass_consumed: float = Field(default=0, ge=0)                 # قيمة الزجاج المستهلك بسعر الشراء (المبيع + الكسر)
    breakage: float = Field(default=0, ge=0)                       # قيمة الكسر والخسائر بسعر الشراء
    offcut_revenue: float = Field(default=0, ge=0)                 # عائد بيع بقايا الزجاج أو السلع المصنوعة منها
    collected: dict[str, float] = {}                               # employee_id -> الصافي المحصَّل كاملًا فوق 7.5 م دج
    m2_by_emp: dict[str, float] = {}                               # employee_id -> الأمتار المقطوعة فوق 1500 م² (الصافي)


class BonusRolesIn(BaseModel):
    roles: dict[str, str]                                          # employee_id -> دور المنحة


async def bonus_params_doc() -> dict:
    d = await db.settings.find_one({"id": "bonus_params"}, {"_id": 0, "id": 0}) or {}
    return bonus_v2.merge(d)


@api.get("/bonus/params")
async def get_bonus_params(_=Depends(admin_only)):
    return await bonus_params_doc()


@api.put("/bonus/params")
async def put_bonus_params(data: BonusParamsIn, _=Depends(admin_only)):
    allowed = bonus_v2.DEFAULTS if await branch_activity() == "workshop" else ("gross_margin",)   # خارج الورشة: هامش ربح الفرع فقط
    clean = {k: float(v) for k, v in data.params.items() if k in allowed and v >= 0}
    if clean.get("gross_margin", 0) > 1:
        raise HTTPException(400, "الهامش بين 0 و100%")
    await db.settings.update_one({"id": "bonus_params"}, {"$set": {"id": "bonus_params", **clean}}, upsert=True)
    return await bonus_params_doc()


@api.put("/bonus/roles")
async def put_bonus_roles(data: BonusRolesIn, _=Depends(admin_only)):
    await workshop_only()
    for eid, role in data.roles.items():
        if role not in bonus_v2.ROLES and role != "":
            raise HTTPException(400, "دور غير صالح")
        await db.employees.update_one({"id": eid}, {"$set": {"bonus_role": role or None}})
    return {"ok": True}


@api.put("/bonus/inputs")
async def put_bonus_inputs(data: BonusInputsIn, user=Depends(admin_only)):
    await workshop_only()
    await month_guard(data.month, user)
    doc = data.model_dump()
    await db.bonus_inputs.update_one({"month": data.month}, {"$set": {**doc, "updated_at": now_utc()}}, upsert=True)
    return await bonus_month_result(data.month)


async def bonus_month_result(month: str) -> dict:
    params = await bonus_params_doc()
    inp = await db.bonus_inputs.find_one({"month": month}, {"_id": 0}) or {"month": month}
    if inp.get("turnover_excess") is None:
        m = await db.sheet_months.find_one({"month": month}, {"_id": 0})
        inp["turnover"] = (m or {}).get("turnover") or 0
    sh = await build_sheet(month)
    sp = sh["params"]
    qmap = {r["id"]: r["q"] for r in sh["rows"]}
    smap = {r["id"]: {"g": r["g"], "wsum": r["wsum"]} for r in sh["rows"]}
    emps = await db.employees.find({"status": "active"}, {"_id": 0}).sort("created_at", 1).to_list(2000)
    staff = [{"id": e["id"], "name": e["full_name"], "role": e["bonus_role"], "weight": e.get("post_weight") or 1,
              "q": qmap.get(e["id"]), "s": smap.get(e["id"], {})} for e in emps if e.get("bonus_role") in bonus_v2.ROLES]
    res = bonus_v2.compute(params, inp, staff)
    res["month"], res["inputs"] = month, inp
    res["unassigned"] = [e["full_name"] for e in emps if e.get("bonus_role") not in bonus_v2.ROLES]
    return res


@api.get("/bonus/month")
async def get_bonus_month(month: Optional[str] = None, _=Depends(admin_only)):
    await workshop_only()
    return await bonus_month_result(month or current_month())


@api.get("/violations-log")
async def get_violations_log(month: Optional[str] = None, date: Optional[str] = None, user=Depends(staff_only)):
    await require(user, "view_violations")
    month = month or current_month()
    params = await sheet_params_doc()
    vtypes = params["violation_types"]
    emps = await db.employees.find({"status": "active"}, {"_id": 0}).sort("created_at", 1).to_list(2000)
    sc = await scope_of(user)
    if sc is not None:
        emps = [e for e in emps if e["id"] in sc]
    mv = await month_violations(month)
    tmap = sheet.type_map(params)
    outs = await month_output(month)
    day = {x["employee_id"]: x for x in await db.violation_logs.find({"date": date}, {"_id": 0}).to_list(2000)} if date else {}
    used = {c for v in mv.values() for c, n in v["counts"].items() if n}
    shown = [t for t in vtypes if t["active"] or t["code"] in used]
    rows = [{"employee_id": e["id"], "name": e["full_name"], "counts": mv.get(e["id"], {}).get("counts", {}),
             "loss": mv.get(e["id"], {}).get("loss", 0.0), "dates": mv.get(e["id"], {}).get("dates", []),
             "day_counts": (day.get(e["id"]) or {}).get("counts", {}), "day_loss": (day.get(e["id"]) or {}).get("loss", 0),
             "day_note": (day.get(e["id"]) or {}).get("note", "")} for e in emps]
    res = sheet.violations_summary(rows, shown)
    for r, e in zip(res["rows"], emps):          # الإنتاج اليومي لأنواع العمولة اليومية
        t = tmap.get(e.get("perf_type", "pool"))
        if t and t["kind"] == "rate" and t.get("daily"):
            o = outs.get(e["id"], {})
            r["output"] = {"label": t["base_label"] or "الإنتاج", "unit": t["unit"], "threshold": t["threshold"], "day_qty": o.get(date, 0) if date else 0,
                           "month_qty": sum(o.values()), "month_excess": sheet.daily_excess(o.values(), t), "days": len(o)}
    # التفتيشات المسجَّلة في هذا الشهر (تاريخ بتاريخ)
    by_date: dict = {}
    names = {e["id"]: e["full_name"] for e in emps}
    for x in await db.violation_logs.find({"month": month}, {"_id": 0}).sort("date", -1).to_list(20000):
        if x["employee_id"] not in names:
            continue
        d = by_date.setdefault(x["date"], {"date": x["date"], "employees": 0, "violations": 0, "loss": 0.0})
        d["employees"] += 1
        d["violations"] += sum(int(n) for n in (x.get("counts") or {}).values())
        d["loss"] += float(x.get("loss") or 0)
    res.update(closed=_closed_info(await month_state(month)), month=month, date=date, types=[t for t in vtypes if t["active"]], alert_threshold=sheet.ALERT_THRESHOLD,
               inspections=list(by_date.values()), loss_total=sum(r["loss"] for r in rows))
    return res


@api.put("/violations-log/entry")
async def put_violation_entry(data: ViolationEntryIn, user=Depends(staff_only)):
    await require(user, "edit_violations")
    if not await db.employees.find_one({"id": data.employee_id}, {"_id": 1}) or not await in_scope(user, data.employee_id):
        raise HTTPException(404, "الموظف غير موجود")
    await month_guard(data.date[:7], user)
    params = await sheet_params_doc()
    codes = {t["code"] for t in params["violation_types"]}
    counts = {c: int(n) for c, n in data.counts.items() if c in codes and int(n or 0) > 0}
    loss = data.loss
    if loss and user["role"] != "admin" and not (await perms_for(user)).get("enter_losses"):
        raise HTTPException(403, "لا تملك صلاحية تسجيل الخسائر")
    key = {"employee_id": data.employee_id, "date": data.date}
    if not counts and not loss and not data.note.strip():
        await db.violation_logs.delete_one(key)
        return {"ok": True, "counts": {}, "deleted": True}
    now = now_utc()
    doc = {**key, "month": data.date[:7], "counts": counts, "loss": loss, "note": data.note, "by": user.get("name"), "by_role": user["role"], "updated_at": now}
    hist = {"at": now, "by": user.get("name") or "", "by_role": user["role"], "counts": counts, "loss": loss, "note": data.note}
    await db.violation_logs.update_one(key, {"$set": doc, "$setOnInsert": {"id": new_id(), "created_at": now, "created_by": user.get("name") or "", "created_by_role": user["role"]},
                                             "$push": {"history": hist}}, upsert=True)
    if counts:
        names = {t["code"]: t["label"] for t in params["violation_types"]}
        notify(await employee_user_ids([data.employee_id]), "تمت إضافة مخالفة إلى سجلك",
               "، ".join(f"{names.get(c, c)} × {n}" for c, n in counts.items()), "/infractions")
    return {"ok": True, "counts": counts}


IMPACT_LABEL = {"days": "التأخرات والغيابات", "hygiene": "الهندام والنظافة", "respect": "الاحترام", "none": "لا يؤثر على المنحة"}


def _vt_note(t: Optional[dict]) -> str:
    if not t or not t.get("weight"):
        return "لا يؤثر على المنحة"
    lim = t.get("limit") or 0
    return f"وزنها {t['weight'] * 100:g}% · تسقط عند {lim:g} مخالفات" if lim > 0 else f"وزنها {t['weight'] * 100:g}%"


def _iso(v) -> Optional[str]:
    if not v:
        return None
    if hasattr(v, "isoformat"):
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return v.isoformat()
    return str(v)


async def violation_timeline(emp_id: str, month: str, show_amount: bool, show_loss: bool = True) -> dict:
    """كل المخالفات المسجَّلة على موظف في شهر، بتاريخ ووقت إضافتها وبمن أضافها وأثر كل تفتيش على نتيجة الأداء والمعامل والمنحة.
    الأثر تراكمي بترتيب الأيام: كل تفتيش = الفرق بين الحساب قبله وبعده."""
    params = await sheet_params_doc()
    res = await build_sheet(month, only_employee=emp_id)
    row = next((r for r in res["rows"] if r["id"] == emp_id), None)
    if not row:
        raise HTTPException(404, "الموظف غير موجود")
    vt_eff = res.get("violation_types") or params["violation_types"]    # أنواع الشهر وقت الإغلاق إن كان مغلقًا
    vtypes = {t["code"]: t for t in vt_eff}
    base_e = {"perf_type": row.get("perf_type"), "post_weight": row.get("post_weight"), "base": row.get("base")}

    def calc(counts: dict, loss: float) -> dict:
        out = sheet.calc_row(res["params"], {**base_e, "losses": loss, "vio_items": sheet.vio_items(vt_eff, counts)}, res["pool_weights"], res["pool"])
        return {"q": out["q"], "r": out["r"], "t": out["t"] if show_amount else None, "s": out["s"] if show_amount else None}

    logs = await db.violation_logs.find({"employee_id": emp_id, "month": month}, {"_id": 0}).sort([("date", 1), ("created_at", 1)]).to_list(500)
    cum_counts: dict = {}
    cum_loss = 0.0
    prev = calc({}, 0.0)
    clean = prev
    entries = []
    for x in logs:
        for c, n in (x.get("counts") or {}).items():
            cum_counts[c] = cum_counts.get(c, 0) + int(n)
        cum_loss += float(x.get("loss") or 0)
        cur = calc(cum_counts, cum_loss)

        def d(k):
            return None if cur[k] is None or prev[k] is None else cur[k] - prev[k]
        items = [{"code": c, "label": (vtypes.get(c) or {}).get("label", c), "count": int(n), "impact": (vtypes.get(c) or {}).get("impact", "none"),
                  "impact_label": _vt_note(vtypes.get(c))} for c, n in (x.get("counts") or {}).items() if int(n or 0) > 0]
        added = x.get("created_at") or x.get("updated_at")
        entries.append({"id": x.get("id"), "date": x["date"], "added_at": _iso(added), "updated_at": _iso(x.get("updated_at")),
                        "added_by": x.get("created_by") or x.get("by") or "", "added_by_role": x.get("created_by_role") or x.get("by_role") or "",
                        "added_by_label": ROLE_LABEL.get(x.get("created_by_role") or x.get("by_role") or "", ""),
                        "edited": bool(x.get("updated_at") and x.get("created_at") and x["updated_at"] != x["created_at"]) or len(x.get("history") or []) > 1,
                        "note": x.get("note") or "", "loss": float(x.get("loss") or 0) if show_loss else 0, "items": items,
                        "effect": {"q_before": prev["q"], "q_after": cur["q"], "q_delta": d("q"), "r_before": prev["r"], "r_after": cur["r"], "r_delta": d("r"),
                                   "t_before": prev["t"], "t_after": cur["t"], "t_delta": d("t")}})
        prev = cur
    entries.reverse()    # الأحدث أولًا
    p = res["params"]
    # ملخص الشهر لكل نوع مخالفة (حتى التي عدّادها صفر): العدد، أول/آخر إضافة، ومعامل المنحة لو سُجّلت هذه المخالفة وحدها
    by_type = []
    for t in vt_eff:
        if t.get("active") is False and not cum_counts.get(t["code"]):
            continue
        n = int(cum_counts.get(t["code"], 0))
        added = [e["added_at"] for e in entries if any(i["code"] == t["code"] for i in e["items"]) and e["added_at"]]
        dates = [e["date"] for e in entries if any(i["code"] == t["code"] for i in e["items"])]
        solo = calc({t["code"]: n}, 0.0) if n else None
        by_type.append({"code": t["code"], "label": t["label"], "impact": t.get("impact", "none"), "impact_label": _vt_note(t),
                        "count": n, "last_date": max(dates) if dates else None, "last_added_at": max(added) if added else None,
                        "solo_r": solo["r"] if solo else None, "solo_r_delta": (solo["r"] - clean["r"]) if solo and solo["r"] is not None and clean["r"] is not None else None})
    rules = [{"group": t["code"], "label": t["label"],
              "text": f"وزنها {t['weight'] * 100:g}% — كل مخالفة تُنقص {100 / t['limit']:g}% من وزنها وتسقط كاملة عند {t['limit']:g} مخالفات" if t["limit"] > 0
              else f"وزنها {t['weight'] * 100:g}% — أي مخالفة تُسقط وزنها كاملًا"}
             for t in vt_eff if t["weight"] > 0 and t.get("active", True)]
    if show_loss:
        rules.append({"group": "loss", "label": "الخسائر", "text": f"الحد {p['loss_limit']:,.0f} دج؛ يتناقص وزن الباب ({p['w_loss'] * 100:g}%) بنسبة الخسارة"})
    return {"month": month, "entries": entries, "count": sum(i["count"] for e in entries for i in e["items"]), "inspections": len(entries),
            "loss_total": cum_loss if show_loss else 0, "by_type": by_type, "now": {"q": prev["q"], "r": prev["r"], "t": prev["t"]}, "clean": {"q": clean["q"], "r": clean["r"], "t": clean["t"]},
            "amount_visible": show_amount, "rules": rules}


@api.get("/me/violations")
async def my_violations(month: Optional[str] = None, user=Depends(current_user)):
    if not user.get("employee_id"):
        raise HTTPException(404, "حسابك غير مرتبط بملف موظف بعد")
    if user["role"] == "employee" and not (await perms_for(user)).get("view_violations"):
        raise HTTPException(403, "لا تملك هذه الصلاحية")
    return await violation_timeline(user["employee_id"], month or current_month(), await own_amount_visible(user), show_loss=user["role"] != "employee")


@api.get("/employees/{eid}/violations")
async def employee_violations(eid: str, month: Optional[str] = None, user=Depends(staff_only)):
    await require(user, "view_violations")
    if not await in_scope(user, eid):
        raise HTTPException(404, "الموظف غير موجود")
    amount = user["role"] == "admin" or bool((await perms_for(user)).get("view_amounts"))
    return await violation_timeline(eid, month or current_month(), amount)


async def own_amount_visible(user: dict) -> bool:
    """هل يرى صاحب الحساب مبلغ منحته بالدينار؟ الافتراضي: لا (النسب فقط) إلا إذا أظهره المسيّر لهذا الموظف."""
    emp = await db.employees.find_one({"id": user.get("employee_id")}, {"_id": 0, "show_bonus_amount": 1}) or {}
    if not emp.get("show_bonus_amount"):
        return False
    if user["role"] == "employee":
        return bool((await perms_for(user)).get("view_amounts"))
    return True


@api.get("/me/sheet")
async def my_sheet(month: Optional[str] = None, user=Depends(current_user)):
    if not user.get("employee_id"):
        raise HTTPException(404, "حسابك غير مرتبط بملف موظف بعد")
    month = month or current_month()
    res = await build_sheet(month, only_employee=user["employee_id"])
    row = next((r for r in res["rows"] if r["id"] == user["employee_id"]), None)
    if not row:
        raise HTTPException(404, "الموظف غير موجود")
    perms = await perms_for(user)
    amount_hidden = not await own_amount_visible(user)
    if amount_hidden:
        for k in ("s", "t", "u"):
            row[k] = None
    if user["role"] == "employee":
        if not perms.get("view_base"):
            row["base"] = None
        if not perms.get("view_violations"):
            row["hits"], row["items"] = None, None
    row.pop("vio_items", None)
    params = res["params"]
    params.pop("violation_types", None)
    return {"month": month, "row": row, "params": params, "perms": perms, "amount_hidden": amount_hidden}


@api.get("/me/history")
async def my_history(months: int = 6, user=Depends(current_user)):
    """أداء الموظف (أو المراقب نفسه) في آخر أشهر: نتيجة الأداء والمنحة والمخالفات."""
    if not user.get("employee_id"):
        raise HTTPException(404, "حسابك غير مرتبط بملف موظف بعد")
    months = max(1, min(int(months), 12))
    show_amount = await own_amount_visible(user)
    y, m = map(int, current_month().split("-"))
    out = []
    for i in range(months):
        mm = m - i
        yy = y + (mm - 1) // 12
        mm = (mm - 1) % 12 + 1
        month = f"{yy:04d}-{mm:02d}"
        res = await build_sheet(month, only_employee=user["employee_id"])
        row = next((r for r in res["rows"] if r["id"] == user["employee_id"]), None)
        if row:
            out.append({"month": month, "q": row["q"], "t": row["t"] if show_amount else None,
                        "violations": row["violations"], "losses": row["losses"]})
    return {"months": out}


# ------------------------------- Announcements ----------------------------
class AnnouncementIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(default="", max_length=2000)
    audience: Literal["all", "employees", "inspectors", "selected"] = "all"
    employee_ids: List[str] = []


def visible_to(a: dict, user: dict) -> bool:
    if user["role"] == "admin":
        return True
    aud = a["audience"]
    if user["role"] == "inspector":
        return aud in ("all", "inspectors")
    return aud in ("all", "employees") or (aud == "selected" and user.get("employee_id") in (a.get("employee_ids") or []))


@api.get("/announcements")
async def list_announcements(user=Depends(current_user)):
    if user["role"] != "admin" and not (await perms_for(user)).get("view_announcements"):
        return []
    items = await db.announcements.find({}, {"_id": 0}).sort("created_at", -1).to_list(200)
    out = []
    for a in items:
        if not visible_to(a, user):
            continue
        read_by = a.get("read_by") or []
        row = {"id": a["id"], "title": a["title"], "body": a.get("body", ""), "audience": a["audience"],
               "employee_ids": a.get("employee_ids") or [], "created_by": a.get("created_by", ""),
               "created_at": a["created_at"].isoformat() if hasattr(a["created_at"], "isoformat") else a["created_at"],
               "read": user["id"] in read_by}
        if user["role"] == "admin" or a.get("created_by_id") == user["id"]:
            row["read_count"] = len(read_by)
        out.append(row)
    return out


@api.post("/announcements")
async def create_announcement(data: AnnouncementIn, user=Depends(staff_only)):
    await require(user, "send_announcements")
    if data.audience == "selected" and not data.employee_ids:
        raise HTTPException(400, "اختر موظفًا واحدًا على الأقل")
    doc = {"id": new_id(), "title": data.title.strip(), "body": data.body.strip(), "audience": data.audience,
           "employee_ids": data.employee_ids if data.audience == "selected" else [], "created_by": user.get("name") or "المسير",
           "created_by_id": user["id"], "created_at": now_utc(), "read_by": []}
    await db.announcements.insert_one(dict(doc))
    try:
        emps = await db.users.find({"role": "employee"}, {"_id": 0, "id": 1, "employee_id": 1}).to_list(2000)
        if doc["audience"] == "selected":
            emps = [u for u in emps if u.get("employee_id") in doc["employee_ids"]]
        emp_ids = [u["id"] for u in emps] if doc["audience"] in ("all", "employees", "selected") else []
        notify(emp_ids, "إعلان جديد", doc["title"], "/notices")
        if doc["audience"] in ("all", "inspectors"):
            notify([u["id"] for u in await db.users.find({"role": {"$in": ["admin", "inspector"]}, "id": {"$ne": user["id"]}}, {"_id": 0, "id": 1}).to_list(50)],
                   "إعلان جديد", doc["title"], "/announcements")
    except Exception as exc:  # noqa: BLE001 — الإشعار لا يمنع نشر الإعلان
        logger.warning("announcement notify: %s", exc)
    return {"id": doc["id"]}


@api.delete("/announcements/{aid}")
async def delete_announcement(aid: str, user=Depends(staff_only)):
    a = await db.announcements.find_one({"id": aid}, {"_id": 0})
    if not a:
        raise HTTPException(404, "الإعلان غير موجود")
    if user["role"] != "admin" and a.get("created_by_id") != user["id"]:
        raise HTTPException(403, "صلاحيات غير كافية")
    await db.announcements.delete_one({"id": aid})
    return {"ok": True}


@api.post("/announcements/{aid}/read")
async def read_announcement(aid: str, user=Depends(current_user)):
    await db.announcements.update_one({"id": aid}, {"$addToSet": {"read_by": user["id"]}})
    return {"ok": True}


# ------------------------------- إشعارات الهاتف (Web Push) -----------------
# تعمل خارج التطبيق عبر خدمة الإشعارات في المتصفح؛ تحتاج VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY (انظر README).
VAPID_PUBLIC = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "https://marhaba-app.onrender.com").strip()


async def ensure_vapid():
    """إن لم تُضبط مفاتيح VAPID في البيئة تُولَّد مرة واحدة وتُحفظ في قاعدة البوابة العامة، فتعمل الإشعارات دون إعداد يدوي."""
    global VAPID_PUBLIC, VAPID_PRIVATE
    if VAPID_PUBLIC and VAPID_PRIVATE:
        return
    doc = await hub_db.settings.find_one({"key": "vapid"}, {"_id": 0})
    if not doc:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        k = ec.generate_private_key(ec.SECP256R1())
        b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
        doc = {"key": "vapid", "private": b64(k.private_numbers().private_value.to_bytes(32, "big")),
               "public": b64(k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)), "created_at": now_utc()}
        await hub_db.settings.insert_one(dict(doc))
    VAPID_PUBLIC, VAPID_PRIVATE = doc["public"], doc["private"]


def _send_one(sub: dict, payload: str) -> Optional[int]:
    """يرسل إشعارًا واحدًا؛ يعيد رمز الحالة عند الفشل (404/410 = اشتراك منتهٍ)."""
    from pywebpush import WebPushException, webpush
    try:
        webpush(subscription_info={"endpoint": sub["endpoint"], "keys": sub["keys"]}, data=payload,
                vapid_private_key=VAPID_PRIVATE, vapid_claims={"sub": VAPID_SUBJECT}, ttl=86400, timeout=10)
        return None
    except WebPushException as exc:
        return getattr(getattr(exc, "response", None), "status_code", 0) or 0
    except Exception as exc:  # noqa: BLE001
        logger.warning("push send failed: %s", exc)
        return 0


async def _notify_task(user_ids: List[str], title: str, body: str, url: str) -> None:
    import json
    subs = await db.push_subs.find({"user_id": {"$in": list(user_ids)}}, {"_id": 0}).to_list(500)
    # أجهزة المسؤول العام المسجَّلة من البوابة العامة (دون تكرار جهاز مسجَّل في الفرع أيضًا)
    seen = {s_["endpoint"] for s_ in subs}
    hub_subs = [s_ for s_ in await hub_db.push_subs.find({"user_id": {"$in": list(user_ids)}}, {"_id": 0}).to_list(50) if s_["endpoint"] not in seen]
    badges: dict = {}
    off = {u["id"] for u in await db.users.find({"id": {"$in": list(user_ids)}}, {"_id": 0}).to_list(500) if await account_disabled(u)}
    subs = [s_ for s_ in subs if s_["user_id"] not in off]
    for uid in {s_["user_id"] for s_ in subs}:   # عدّاد غير المقروء الذي يظهر على أيقونة التطبيق
        try:
            u = await db.users.find_one({"id": uid}, {"_id": 0})
            sm = await _summary_for(u) if u else {}
            badges[uid] = int(sm.get("total", 0)) + int(sm.get("announcements", 0))
        except Exception as exc:  # noqa: BLE001
            logger.warning("badge count failed: %s", exc)
            badges[uid] = 1
    for sub in subs:
        payload = json.dumps({"title": title, "body": body[:140], "url": url, "badge": max(1, badges.get(sub["user_id"], 1))}, ensure_ascii=False)
        code = await asyncio.to_thread(_send_one, sub, payload)
        if code in (404, 410):
            await db.push_subs.delete_one({"user_id": sub["user_id"], "endpoint": sub["endpoint"]})
    await _send_hub_subs(hub_subs, title, body)


async def _send_hub_subs(subs: List[dict], title: str, body: str) -> None:
    import json
    for sub in subs:
        code = await asyncio.to_thread(_send_one, sub, json.dumps({"title": title, "body": body[:240], "url": "/hub", "badge": 1}, ensure_ascii=False))
        if code in (404, 410):
            await hub_db.push_subs.delete_one({"user_id": sub["user_id"], "endpoint": sub["endpoint"]})


def notify(user_ids, title: str, body: str, url: str = "/") -> None:
    """إشعار لا يعطّل الطلب الأصلي: يُرسل في الخلفية ويتجاهل الأخطاء."""
    ids = [u for u in set(user_ids) if u]
    if not (VAPID_PUBLIC and VAPID_PRIVATE) or not ids:
        return
    asyncio.create_task(_notify_task(ids, title, body, url))


async def staff_ids(supervisor_too: bool, emp_id: Optional[str] = None) -> List[str]:
    q = {"role": {"$in": ["admin", "inspector"] if supervisor_too else ["admin"]}}
    out = []
    for u in await db.users.find(q, {"_id": 0, "id": 1, "role": 1, "scope_positions": 1, "scope_employees": 1, "employee_id": 1}).to_list(100):
        if emp_id and not await in_scope(u, emp_id):
            continue
        if u["role"] == "admin" or (await perms_for(u)).get("handle_requests"):
            out.append(u["id"])
    return out


async def employee_user_ids(emp_ids: List[str]) -> List[str]:
    return [u["id"] for u in await db.users.find({"employee_id": {"$in": emp_ids}}, {"_id": 0, "id": 1}).to_list(500)]


class PushSubIn(BaseModel):
    endpoint: str = Field(min_length=10, max_length=1000)
    keys: dict


class PushUnsubIn(BaseModel):
    endpoint: str


@api.get("/push/key")
async def push_key(_=Depends(current_user)):
    return {"key": VAPID_PUBLIC or None}


@api.post("/push/subscribe")
async def push_subscribe(data: PushSubIn, user=Depends(current_user)):
    if not data.keys.get("p256dh") or not data.keys.get("auth"):
        raise HTTPException(400, "اشتراك غير صالح")
    await (hub_db if user["role"] == "owner" else db).push_subs.update_one({"user_id": user["id"], "endpoint": data.endpoint},
                                  {"$set": {"keys": {"p256dh": str(data.keys["p256dh"]), "auth": str(data.keys["auth"])}, "created_at": now_utc()}}, upsert=True)
    return {"ok": True}


@api.post("/push/unsubscribe")
async def push_unsubscribe(data: PushUnsubIn, user=Depends(current_user)):
    if user.get("is_owner"):
        await hub_db.push_subs.delete_one({"user_id": user["id"], "endpoint": data.endpoint})
    if user["role"] != "owner":
        await db.push_subs.delete_one({"user_id": user["id"], "endpoint": data.endpoint})
    return {"ok": True}


# ------------------------------- المرفقات ----------------------------------
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_FILES_PER_MSG = 5
BLOCKED_EXT = {"exe", "bat", "cmd", "com", "scr", "msi", "js", "vbs", "ps1", "sh", "jar", "apk", "dll", "html", "htm", "svg"}


class FileIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    type: str = Field(default="application/octet-stream", max_length=100)
    data: str                                             # base64 بلا بادئة


async def store_files(coll, owner_id: str, files: List[FileIn], generic_names: bool = False) -> List[dict]:
    """يتحقق من كل المرفقات أولًا ثم يحفظها، ويعيد بياناتها الوصفية. `owner_id` = المجموعة أو المحادثة أو الطلب."""
    if len(files) > MAX_FILES_PER_MSG:
        raise HTTPException(400, f"الحد الأقصى {MAX_FILES_PER_MSG} ملفات في الرسالة")
    docs = []
    for i, f in enumerate(files, 1):
        ext = f.name.rsplit(".", 1)[-1].strip().lower() if "." in f.name else ""
        if ext in BLOCKED_EXT:
            raise HTTPException(400, f"نوع الملف غير مسموح: {f.name}")
        try:
            raw = base64.b64decode(f.data, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "ملف غير صالح")
        if not raw:
            raise HTTPException(400, f"الملف {f.name} فارغ")
        if len(raw) > MAX_FILE_BYTES:
            raise HTTPException(400, f"الملف {f.name} أكبر من 5 ميغابايت")
        name = f"مرفق-{i}" + (f".{ext}" if ext else "") if generic_names else f.name     # الشكوى المجهولة: اسم الملف قد يكشف صاحبه
        docs.append({"id": new_id(), "group_id": owner_id, "name": name, "type": f.type, "size": len(raw), "data": f.data})
    if docs:
        await coll.insert_many([dict(d) for d in docs])
    return [{k: d[k] for k in ("id", "name", "type", "size")} for d in docs]


async def read_file(coll, owner_id: str, fid: str) -> dict:
    f = await coll.find_one({"id": fid, "group_id": owner_id}, {"_id": 0})
    if not f:
        raise HTTPException(404, "الملف غير موجود")
    return f


# ------------------------------- الطلبات والنماذج ---------------------------
# كل طلب = نموذج رقمي (شكوى، إذن خروج، تبرير غياب، سؤال) يرسله العامل إلى مسؤوله المباشر أو المسيّر،
# أو «استفسار كتابي» يرسله المسيّر/المراقب إلى عامل ويجب عليه الرد كتابةً. لكل طلب سلسلة ردود وقرار.
REQUEST_KINDS = {
    "complaint": {"label": "شكوى", "to": ["manager", "supervisor", "owner"], "decision": False, "anonymous_ok": True},
    "leave_exit": {"label": "إذن بالخروج", "to": ["supervisor", "manager"], "decision": True},
    "absence_excuse": {"label": "تبرير غياب", "to": ["supervisor", "manager"], "decision": True},
    "leave": {"label": "طلب عطلة", "to": ["supervisor", "manager"], "decision": True},
    "advance": {"label": "طلب تسبيق", "to": ["manager"], "decision": True},      # المبلغ معلومة خاصة: للمسيّر وحده
    "question": {"label": "سؤال / استفسار", "to": ["supervisor", "manager", "owner"], "decision": False},
    "written_inquiry": {"label": "استفسار كتابي", "to": [], "decision": False},
}
REQUEST_STATUS = {"new": "جديد", "answered": "تم الرد", "approved": "موافَق عليه", "rejected": "مرفوض", "issued": "سُلِّم — ينتظر تأكيد العامل", "received": "تم الاستلام",
                  "closed": "مغلق", "withdrawn": "مسحوب"}
ROLE_LABEL = {"admin": "المسيّر", "inspector": "مسؤول / مراقب", "employee": "عامل", "owner": "المسؤول العام"}
TO_LABEL = {"supervisor": "المسؤول المباشر", "manager": "المسيّر", "owner": "المسيّر العام"}
SUPERVISOR_TITLE = {"workshop": "مسؤول الورشة", "mirrors": "مسؤول ورشة المرايا"}   # بقية الأنشطة: «المسؤول المباشر»
ANON_NAME = "مجهول"


async def to_labels() -> dict:
    """تسميات المستلمين في الفرع الحالي: لا يظهر «مسؤول الورشة» إلا في فرع الورشة."""
    return {**TO_LABEL, "supervisor": SUPERVISOR_TITLE.get(await branch_activity(), TO_LABEL["supervisor"])}


async def supervisors_for(emp_id: str) -> List[str]:
    """أسماء مراقبي هذا العامل فعلًا في فرعه (نشطون، ومخوَّلون بالرد على الطلبات). قائمة فارغة = لا مسؤول مباشر له."""
    if not (await get_perms())["inspector"].get("handle_requests"):
        return []
    out = []
    for u in await db.users.find({"role": "inspector"}, {"_id": 0}).to_list(200):
        if u.get("employee_id") == emp_id or not await in_scope(u, emp_id):
            continue
        if u.get("employee_id"):
            e = await db.employees.find_one({"id": u["employee_id"]}, {"_id": 0, "status": 1})
            if not e or e.get("status") != "active":
                continue
        out.append(u.get("name") or "المراقب")
    return out


class RequestIn(BaseModel):
    kind: Literal["complaint", "leave_exit", "absence_excuse", "leave", "advance", "question", "written_inquiry"]
    to: Literal["supervisor", "manager", "owner"] = "manager"
    anonymous: bool = False                 # شكوى بدون اسم: لا يرى المستلم هوية صاحبها
    subject: str = Field(default="", max_length=140)
    body: str = Field(default="", max_length=3000)
    fields: dict = {}
    employee_id: Optional[str] = None      # للاستفسار الكتابي: العامل المعني
    deadline_hours: int = Field(default=48, ge=1, le=720)
    files: List[FileIn] = []


class ReplyIn(BaseModel):
    text: str = Field(default="", max_length=3000)
    files: List[FileIn] = []


LEAVE_TYPES = {"annual": "عطلة سنوية", "family": "ظرف عائلي", "sick": "مرضية", "unpaid": "دون أجر", "other": "أخرى"}


class DecideIn(BaseModel):
    decision: Literal["approved", "rejected", "closed"]
    note: str = Field(default="", max_length=1000)
    amount: Optional[float] = Field(default=None, gt=0)      # التسبيق: المبلغ الموافَق عليه إن كان أقل من المطلوب


def _clean_fields(kind: str, f: dict) -> dict:
    def s(k, n=200): return str(f.get(k, "") or "").strip()[:n]
    if kind == "leave_exit":
        if not s("date") or not s("from_time"):
            raise HTTPException(400, "حدّد تاريخ الخروج وساعته")
        return {"date": s("date", 10), "from_time": s("from_time", 5), "to_time": s("to_time", 5)}
    if kind == "absence_excuse":
        if not s("from_date"):
            raise HTTPException(400, "حدّد تاريخ الغياب")
        return {"from_date": s("from_date", 10), "to_date": s("to_date", 10) or s("from_date", 10), "has_document": bool(f.get("has_document"))}
    if kind == "leave":
        try:
            d1, d2 = date_cls.fromisoformat(s("from_date", 10)), date_cls.fromisoformat(s("to_date", 10) or s("from_date", 10))
        except ValueError:
            raise HTTPException(400, "اكتب تاريخي العطلة بالصيغة سنة-شهر-يوم")
        if d2 < d1 or (d2 - d1).days > 365:
            raise HTTPException(400, "تاريخ نهاية العطلة غير صالح")
        t = s("leave_type") if s("leave_type") in LEAVE_TYPES else "annual"
        return {"leave_type": t, "leave_label": LEAVE_TYPES[t], "from_date": d1.isoformat(), "to_date": d2.isoformat(), "days": (d2 - d1).days + 1}
    if kind == "advance":
        try:
            amount = float(f.get("amount"))
        except (TypeError, ValueError):
            amount = 0
        if not 0 < amount < 1e9:
            raise HTTPException(400, "اكتب مبلغ التسبيق")
        return {"amount": round(amount, 2)}
    return {}


async def leave_overlaps(r: dict) -> List[dict]:
    """زملاء من المنصب نفسه لهم عطلة مقبولة في الفترة ذاتها."""
    f = r.get("fields") or {}
    if r["kind"] != "leave":
        return []
    me = await db.employees.find_one({"id": r["employee_id"]}, {"_id": 0, "position_id": 1}) or {}
    mates = [e["id"] for e in await db.employees.find({"position_id": me.get("position_id"), "status": "active", "id": {"$ne": r["employee_id"]}}, {"_id": 0, "id": 1}).to_list(500)]
    rows = await db.requests.find({"kind": "leave", "status": "approved", "employee_id": {"$in": mates}, "fields.from_date": {"$lte": f["to_date"]}, "fields.to_date": {"$gte": f["from_date"]}}, {"_id": 0, "thread": 0}).to_list(50)
    return [{"name": x["employee_name"], "from_date": x["fields"]["from_date"], "to_date": x["fields"]["to_date"]} for x in rows]


def _req_iso(r: dict) -> dict:
    out = dict(r)
    for k in ("created_at", "updated_at", "due_at"):
        if hasattr(out.get(k), "isoformat"):
            v = out[k]
            if v.tzinfo is None:
                v = v.replace(tzinfo=timezone.utc)
            out[k] = v.isoformat()
    for k in ("delivered", "received", "decision"):
        if isinstance(out.get(k), dict) and hasattr(out[k].get("at"), "isoformat"):
            out[k] = {**out[k], "at": _iso(out[k]["at"])}
    out["thread"] = [{**t, "at": (t["at"].replace(tzinfo=timezone.utc) if t["at"].tzinfo is None else t["at"]).isoformat() if hasattr(t["at"], "isoformat") else t["at"]} for t in r.get("thread", [])]
    return out


def _is_staff(user: dict) -> bool:
    return user["role"] in ("admin", "inspector")


async def _can_see_request(r: dict, user: dict) -> bool:
    if user["role"] == "admin":
        if r.get("to") == "owner":      # الموجَّه إلى المسيّر العام لا يراه مسيّر الفرع
            return bool(user.get("is_owner"))
        return True
    if user["role"] == "inspector":
        if r.get("created_by_id") == user["id"]:
            return True
        if not await in_scope(user, r.get("employee_id")):
            return False
        return r.get("to") == "supervisor" or (r["kind"] == "written_inquiry" and r.get("created_by_role") == "inspector")
    return r.get("employee_id") == user.get("employee_id") and bool(user.get("employee_id"))


def _is_author(r: dict, user: dict) -> bool:
    return user["role"] == "employee" and r.get("employee_id") == user.get("employee_id") and bool(user.get("employee_id"))


def _hide_identity(out: dict, r: dict, user: dict) -> dict:
    """الشكوى المجهولة: يُحجب اسم صاحبها ومنصبه ومعرّفاته عن كل من يراها غير صاحبها."""
    if not r.get("anonymous") or _is_author(r, user):
        return out
    for k in ("employee_id", "created_by_id"):
        out.pop(k, None)
    out["employee_name"], out["position_name"], out["created_by"] = ANON_NAME, "", ANON_NAME
    if isinstance(out.get("thread"), list):
        out["thread"] = [({**t, "by_name": ANON_NAME, "by_id": None} if t.get("by_role") == "employee" else t) for t in out["thread"]]
    return out


LATE_HOURS = 24
LOCAL_TZ = timezone(timedelta(hours=1))      # توقيت الجزائر (ثابت طوال السنة)


def _aware(d: datetime) -> datetime:
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d


def _late(r: dict, now: Optional[datetime] = None) -> bool:
    """طلب عامل لم يردّ عليه أحد منذ أكثر من 24 ساعة."""
    return r["status"] == "new" and r["kind"] != "written_inquiry" and _aware(r["created_at"]) < (now or now_utc()) - timedelta(hours=LATE_HOURS)


async def remind_branch(now: datetime) -> None:
    """داخل سياق الفرع. تذكير واحد لكل طلب: للمستلم بعد 24 ساعة دون رد (إشعار واحد يجمع الطلبات)، وللعامل قبل انتهاء مهلة الاستفسار الكتابي."""
    late: dict = {}
    for r in await db.requests.find({"status": "new", "reminded_at": None}, {"_id": 0, "thread": 0}).to_list(2000):
        if r["kind"] == "written_inquiry":
            if not r.get("due_at"):
                continue
            due, made = _aware(r["due_at"]), _aware(r["created_at"])
            if not (due - min(timedelta(hours=14), (due - made) / 2) <= now < due):
                continue
            hrs = max(1, round((due - now).total_seconds() / 3600))
            ids, msg = await employee_user_ids([r["employee_id"]]), f"{r['subject']} — بقي نحو {hrs} ساعة للرد كتابيًا"
        elif _late(r, now):
            ids, msg = await _request_recipients(r.get("to") or "manager", r["employee_id"]), None
        else:
            continue
        await db.requests.update_one({"id": r["id"]}, {"$set": {"reminded_at": now}})
        if msg:
            notify(ids, "مهلة الاستفسار الكتابي تقترب", msg, f"/request/{r['id']}")
        else:
            for u in ids:
                late[u] = late.get(u, 0) + 1
    for u, n in late.items():
        notify([u], "طلبات تنتظر ردّك", f"{n} طلب دون رد منذ أكثر من {LATE_HOURS} ساعة" if n == 1 else f"عدد الطلبات دون رد منذ أكثر من {LATE_HOURS} ساعة: {n}", "/inbox")


def _preview(m: dict) -> str:
    return (m.get("text") or "")[:90] or ("📎 " + m["files"][0]["name"] if m.get("files") else "")


def _req_summary(r: dict, user: dict, labels: dict = TO_LABEL) -> dict:
    due = r.get("due_at")
    overdue = bool(due and r["status"] == "new" and r["kind"] == "written_inquiry" and (due.replace(tzinfo=timezone.utc) if due.tzinfo is None else due) < now_utc())
    unread = r.get("unread_staff") if _is_staff(user) else r.get("unread_employee")
    last = (r.get("thread") or [])[-1:] or [{}]
    o = _req_iso({k: r.get(k) for k in ("id", "ref", "kind", "to", "subject", "status", "employee_id", "employee_name", "position_name", "created_at", "updated_at", "due_at", "created_by", "created_by_role")})
    o.update({"kind_label": REQUEST_KINDS.get(r["kind"], {"label": "طلب"})["label"], "status_label": REQUEST_STATUS[r["status"]], "overdue": overdue, "unread": bool(unread),
              "late": _is_staff(user) and _late(r), "replies": len(r.get("thread") or []), "last_text": _preview(last[0]),
              "to_label": labels.get(r.get("to"), ""), "anonymous": bool(r.get("anonymous"))})
    o.pop("thread", None)
    return _hide_identity(o, r, user)


async def _next_ref() -> str:
    n = await db.requests.count_documents({}) + 1
    return f"REQ-{datetime.now().year}-{n:04d}"


async def _request_recipients(to: str, emp_id: str) -> List[str]:
    """من يُشعَر بطلب جديد: المسيّر العام وحده إذا وُجِّه إليه، وإلا المسيّر (+ المسؤول المباشر إن وُجِّه إليه)."""
    if to == "owner":
        return [o["id"] for o in await hub_db.owners.find({}, {"_id": 0, "id": 1}).to_list(20)]
    return await staff_ids(to == "supervisor", emp_id)


@api.get("/requests/kinds")
async def request_kinds(user=Depends(current_user)):
    if user["role"] == "owner":
        raise HTTPException(403, "غير متاح")
    return [{"kind": k, **v} for k, v in REQUEST_KINDS.items() if (k == "written_inquiry") == _is_staff(user)]


@api.get("/requests/recipients")
async def request_recipients(user=Depends(current_user)):
    """المستلمون المتاحون لهذا العامل في فرعه هو: لا يُعرض «المسؤول المباشر» إن لم يكن له مسؤول."""
    if user["role"] != "employee" or not user.get("employee_id"):
        return []
    labels, sups = await to_labels(), await supervisors_for(user["employee_id"])
    out = [{"key": "supervisor", "label": labels["supervisor"], "names": sups}] if sups else []
    return out + [{"key": k, "label": labels[k], "names": []} for k in ("manager", "owner")]


@api.post("/requests")
async def create_request(data: RequestIn, user=Depends(current_user)):
    if user["role"] == "owner":
        raise HTTPException(403, "غير متاح")
    spec = REQUEST_KINDS[data.kind]
    emp = None
    if data.kind == "written_inquiry":
        if not _is_staff(user):
            raise HTTPException(403, "الاستفسار الكتابي يصدر من الإدارة فقط")
        await require(user, "handle_requests")
        if not data.employee_id:
            raise HTTPException(400, "اختر العامل المعني")
        emp = await db.employees.find_one({"id": data.employee_id}, {"_id": 0})
        if not emp:
            raise HTTPException(404, "العامل غير موجود")
        if not data.subject.strip() or not data.body.strip():
            raise HTTPException(400, "اكتب موضوع الاستفسار ونصه")
        to = "manager"
    else:
        if user["role"] != "employee" or not user.get("employee_id"):
            raise HTTPException(403, "هذا النموذج يقدّمه العامل")
        if not (await perms_for(user)).get("send_requests"):
            raise HTTPException(403, "لا تملك صلاحية تقديم الطلبات")
        emp = await db.employees.find_one({"id": user["employee_id"]}, {"_id": 0})
        to = data.to if data.to in spec["to"] else spec["to"][0]
        if to == "supervisor" and not await supervisors_for(user["employee_id"]):
            to = "manager"      # لا مسؤول مباشر لهذا العامل في فرعه: يصل الطلب إلى مسيّر الفرع
        if data.kind in ("complaint", "question") and not data.body.strip():
            raise HTTPException(400, "اكتب نص الطلب")
        if data.kind == "advance" and not data.body.strip():
            raise HTTPException(400, "اكتب سبب طلب التسبيق")
        if data.kind == "complaint" and not data.subject.strip():
            raise HTTPException(400, "اكتب موضوع الشكوى")
    pos = await db.positions.find_one({"id": (emp or {}).get("position_id")}, {"_id": 0, "name": 1}) or {}
    fields = _clean_fields(data.kind, data.fields or {})
    now = now_utc()
    subject = data.subject.strip() or {"leave_exit": "طلب إذن بالخروج", "absence_excuse": "تبرير غياب", "leave": "طلب عطلة", "advance": "طلب تسبيق"}.get(data.kind, spec["label"])
    anonymous = bool(data.anonymous and spec.get("anonymous_ok") and data.kind != "written_inquiry")
    rid, thread = new_id(), []
    metas = await store_files(db.group_files, rid, data.files, generic_names=anonymous)
    if metas and data.kind == "absence_excuse":
        fields["has_document"] = True
    if data.body.strip() or metas:
        thread.append({"files": metas, "id": new_id(), "by_id": user["id"], "by_name": user.get("name") or "", "by_role": user["role"], "text": data.body.strip(), "at": now, "type": "message"})
    doc = {"id": rid, "ref": await _next_ref(), "kind": data.kind, "to": to, "subject": subject, "fields": fields, "status": "new", "anonymous": anonymous,
           "employee_id": emp["id"], "employee_name": emp["full_name"], "position_name": pos.get("name", ""),
           "created_by": user.get("name") or "", "created_by_id": user["id"], "created_by_role": user["role"],
           "created_at": now, "updated_at": now, "thread": thread,
           "due_at": (now + timedelta(hours=data.deadline_hours)) if data.kind == "written_inquiry" else None,
           "unread_staff": data.kind != "written_inquiry", "unread_employee": data.kind == "written_inquiry"}
    await db.requests.insert_one(dict(doc))
    if data.kind == "written_inquiry":
        notify(await employee_user_ids([emp["id"]]), "استفسار كتابي من الإدارة", doc["subject"], f"/request/{doc['id']}")
    else:
        who = ANON_NAME if anonymous else emp["full_name"]
        notify(await _request_recipients(to, emp["id"]), f"{spec['label']} جديد", f"{who}: {doc['subject']}", f"/request/{doc['id']}")
    return {"id": doc["id"], "ref": doc["ref"]}


@api.get("/requests")
async def list_requests(status: Optional[str] = None, kind: Optional[str] = None, user=Depends(current_user)):
    if user["role"] == "owner":
        return []
    if _is_staff(user) and user["role"] != "admin" and not (await perms_for(user)).get("handle_requests"):
        return []
    q: dict = {}
    if user["role"] == "employee":
        if not user.get("employee_id"):
            return []
        q["employee_id"] = user["employee_id"]
    if status:
        q["status"] = status
    if kind:
        q["kind"] = kind
    items = await db.requests.find(q, {"_id": 0}).sort("updated_at", -1).to_list(500)
    labels = await to_labels()
    return [_req_summary(r, user, labels) for r in items if await _can_see_request(r, user)]


async def _summary_for(user: dict) -> dict:
    if user["role"] == "owner":
        return {"requests": 0, "chat": 0, "announcements": 0, "total": 0}
    # غير المقروء فقط وبالحقول اللازمة وحدها: هذا العدّاد يُطلب كل 30 ثانية من كل جهاز
    reqs = 0
    if not (_is_staff(user) and user["role"] != "admin" and not (await perms_for(user)).get("handle_requests")):
        rq = {"unread_staff": True} if _is_staff(user) else {"employee_id": user.get("employee_id"), "unread_employee": True}
        fields = {"_id": 0, "to": 1, "kind": 1, "employee_id": 1, "created_by_id": 1, "created_by_role": 1}
        for r in await db.requests.find(rq, fields).to_list(2000):
            reqs += 1 if await _can_see_request(r, user) else 0
    chats = await db.chats.find({f"unread.{user['id']}": {"$gt": 0}}, {"_id": 0, "unread": 1}).to_list(500)
    chat_n = sum(int((c.get("unread") or {}).get(user["id"], 0)) for c in chats)
    anns = await db.announcements.find({"read_by": {"$ne": user["id"]}}, {"_id": 0, "audience": 1, "employee_ids": 1}).to_list(300)
    ann_n = sum(1 for a in anns if visible_to(a, user))
    return {"requests": reqs, "chat": chat_n, "announcements": ann_n, "total": reqs + chat_n}


@api.get("/requests/summary")
async def requests_summary(user=Depends(current_user)):
    return await _summary_for(user)


@api.get("/requests/{rid}")
async def get_request(rid: str, user=Depends(current_user)):
    r = await db.requests.find_one({"id": rid}, {"_id": 0})
    if not r or not await _can_see_request(r, user):
        raise HTTPException(404, "الطلب غير موجود")
    flag = "unread_staff" if _is_staff(user) else "unread_employee"
    if r.get(flag):
        await db.requests.update_one({"id": rid}, {"$set": {flag: False}})
    spec = REQUEST_KINDS.get(r["kind"], {"label": "طلب", "decision": False})
    out = _req_iso(r)
    out.pop("unread_staff", None)
    out.pop("unread_employee", None)
    out.update({"to_label": (await to_labels()).get(r.get("to"), ""), "anonymous": bool(r.get("anonymous")), "is_mine": _is_author(r, user)})
    _hide_identity(out, r, user)
    perms = await perms_for(user)
    out.update({"kind_label": spec["label"], "status_label": REQUEST_STATUS[r["status"]], "decision_kind": spec["decision"],
                "can_decide": _is_staff(user) and bool(perms.get("decide_requests")) and r["status"] in ("new", "answered", "approved") and spec["decision"],
                "can_reply": r["status"] not in ("closed", "withdrawn") and (not _is_staff(user) or bool(perms.get("handle_requests"))),
                "can_withdraw": user["role"] == "employee" and r["status"] == "new" and r["kind"] != "written_inquiry",
                # لا يُغلق تسبيق مقبول قبل أن يؤكد العامل استلامه
                "can_close": _is_staff(user) and r["status"] not in ("closed", "withdrawn") and not (r["kind"] == "advance" and r["status"] in ("approved", "issued")),
                "can_deliver": r["kind"] == "advance" and r["status"] == "approved" and user["role"] == "admin",
                "can_receive": r["kind"] == "advance" and r["status"] == "issued" and _is_author(r, user),
                "overlaps": await leave_overlaps(r) if _is_staff(user) else [],
                "absences": [{k: d[k] for k in ("date", "count", "closed")} for d in await excused_absences(r)] if user["role"] == "admin" else []})
    return out


@api.post("/requests/{rid}/reply")
async def reply_request(rid: str, data: ReplyIn, user=Depends(current_user)):
    r = await db.requests.find_one({"id": rid}, {"_id": 0})
    if not r or not await _can_see_request(r, user):
        raise HTTPException(404, "الطلب غير موجود")
    if r["status"] in ("closed", "withdrawn"):
        raise HTTPException(400, "الطلب مغلق")
    staff = _is_staff(user)
    if staff:
        await require(user, "handle_requests")
    if not data.text.strip() and not data.files:
        raise HTTPException(400, "اكتب الرد أو أرفق ملفًا")
    metas = await store_files(db.group_files, rid, data.files, generic_names=bool(r.get("anonymous")) and not staff)
    now = now_utc()
    msg = {"id": new_id(), "by_id": user["id"], "by_name": user.get("name") or "", "by_role": user["role"], "text": data.text.strip(), "files": metas, "at": now, "type": "message"}
    upd = {"updated_at": now, "unread_employee": staff, "unread_staff": not staff}
    if r["status"] == "new" and (staff != (r["kind"] == "written_inquiry")):
        upd["status"] = "answered"      # ردّ الطرف المعنيّ على الطلب
    elif r["kind"] == "written_inquiry" and not staff and r["status"] == "new":
        upd["status"] = "answered"
    await db.requests.update_one({"id": rid}, {"$set": upd, "$push": {"thread": msg}})
    if staff:
        notify(await employee_user_ids([r["employee_id"]]), "ردّ على طلبك", f"{user.get('name') or 'الإدارة'}: {_preview(msg)}", f"/request/{rid}")
    else:
        who = ANON_NAME if r.get("anonymous") else r["employee_name"]
        notify(await _request_recipients("owner" if r.get("to") == "owner" else ("supervisor" if (r.get("to") == "supervisor" or r["kind"] == "written_inquiry") else "manager"), r["employee_id"]), f"ردّ من {who}", _preview(msg), f"/request/{rid}")
    return {"ok": True}


@api.get("/requests/{rid}/files/{fid}")
async def request_file(rid: str, fid: str, user=Depends(current_user)):
    r = await db.requests.find_one({"id": rid}, {"_id": 0, "thread": 0})
    if not r or not await _can_see_request(r, user):
        raise HTTPException(404, "الطلب غير موجود")
    return await read_file(db.group_files, rid, fid)


@api.post("/requests/{rid}/decide")
async def decide_request(rid: str, data: DecideIn, user=Depends(staff_only)):
    r = await db.requests.find_one({"id": rid}, {"_id": 0})
    if not r or not await _can_see_request(r, user):
        raise HTTPException(404, "الطلب غير موجود")
    if data.decision == "closed":
        pass
    else:
        await require(user, "decide_requests")
        if not REQUEST_KINDS.get(r["kind"], {}).get("decision"):
            raise HTTPException(400, "لا يتطلب هذا النوع قرارًا")
        if r["status"] in ("closed", "withdrawn", "rejected", "issued", "received"):
            raise HTTPException(400, "تم البتّ في هذا الطلب")
    if data.decision == "closed" and r["status"] in ("closed", "withdrawn"):
        raise HTTPException(400, "الطلب مغلق")
    if data.decision == "closed" and r["kind"] == "advance" and r["status"] in ("approved", "issued"):
        raise HTTPException(400, "لا يُغلق التسبيق قبل أن يؤكد العامل استلامه")
    extra: dict = {}
    if r["kind"] == "advance" and data.decision == "approved":
        ok = round(data.amount or r["fields"]["amount"], 2)
        if ok > r["fields"]["amount"]:
            raise HTTPException(400, "المبلغ الموافَق عليه أكبر من المطلوب")
        extra["fields.approved_amount"] = ok
    now = now_utc()
    label = {"approved": "الموافقة على الطلب", "rejected": "رفض الطلب", "closed": "إغلاق الطلب"}[data.decision]
    full = label + (f" — المبلغ الموافَق عليه: {extra['fields.approved_amount']:,.0f} دج" if extra else "")
    msg = {"id": new_id(), "by_id": user["id"], "by_name": user.get("name") or "", "by_role": user["role"],
           "text": full + (f": {data.note.strip()}" if data.note.strip() else ""), "at": now, "type": "decision"}
    await db.requests.update_one({"id": rid}, {"$set": {**extra, "status": data.decision, "updated_at": now, "unread_employee": True, "unread_staff": False,
                                                       "decision": {"by": user.get("name") or "", "role": user["role"], "at": now, "note": data.note.strip()}},
                                              "$push": {"thread": msg}})
    notify(await employee_user_ids([r["employee_id"]]), "قرار بخصوص طلبك", label, f"/request/{rid}")
    return {"ok": True}


async def _advance_step(rid: str, user: dict, need: str, new: str, field: str, text: str) -> dict:
    """خطوة موثَّقة بالتاريخ والاسم في مسار التسبيق. الشرط على الحالة داخل التحديث يمنع التنفيذ مرتين."""
    r = await db.requests.find_one({"id": rid, "kind": "advance"}, {"_id": 0})
    if not r or not await _can_see_request(r, user):
        raise HTTPException(404, "الطلب غير موجود")
    now = now_utc()
    msg = {"id": new_id(), "by_id": user["id"], "by_name": user.get("name") or "", "by_role": user["role"],
           "text": f"{text}: {r['fields'].get('approved_amount', r['fields']['amount']):,.0f} دج", "at": now, "type": "decision"}
    staff = _is_staff(user)
    res = await db.requests.update_one({"id": rid, "status": need}, {"$set": {"status": new, field: {"by": user.get("name") or "", "at": now}, "updated_at": now,
                                                                              "unread_employee": staff, "unread_staff": not staff}, "$push": {"thread": msg}})
    if not res.modified_count:
        raise HTTPException(400, "هذه الخطوة غير متاحة في حالة الطلب الحالية")
    return r


@api.post("/requests/{rid}/advance-delivered")
async def advance_delivered(rid: str, user=Depends(admin_only)):
    r = await _advance_step(rid, user, "approved", "issued", "delivered", "سلّم المسيّر التسبيق")
    notify(await employee_user_ids([r["employee_id"]]), "سُلِّم التسبيق", "افتح الطلب واضغط «استلمت التسبيق» للتأكيد", f"/request/{rid}")
    return {"ok": True}


@api.post("/requests/{rid}/advance-received")
async def advance_received(rid: str, user=Depends(current_user)):
    if user["role"] != "employee":
        raise HTTPException(403, "تأكيد الاستلام للعامل صاحب الطلب")
    r = await _advance_step(rid, user, "issued", "received", "received", "أكّد العامل استلام التسبيق")
    notify(await staff_ids(False), "تأكيد استلام تسبيق", r["employee_name"], f"/request/{rid}")
    return {"ok": True}


async def excused_absences(r: dict) -> List[dict]:
    """مخالفات الغياب المسجَّلة على العامل في أيام تبرير مقبول: [{date, count, codes, closed}]."""
    f = r.get("fields") or {}
    if r["kind"] not in ("absence_excuse", "leave") or r["status"] != "approved":
        return []
    d1, d2 = f.get("from_date") or "", f.get("to_date") or f.get("from_date") or ""
    if not re.match(DATE_RE, d1) or not re.match(DATE_RE, d2):
        return []
    codes = [t["code"] for t in (await sheet_params_doc())["violation_types"] if t["code"] == "absence" or "غياب" in t["label"]]
    out = []
    for x in await db.violation_logs.find({"employee_id": r["employee_id"], "date": {"$gte": d1, "$lte": d2}}, {"_id": 0}).sort("date", 1).to_list(100):
        hit = [c for c in codes if int((x.get("counts") or {}).get(c) or 0) > 0]
        if hit:
            out.append({"date": x["date"], "count": sum(int(x["counts"][c]) for c in hit), "codes": hit,
                        "closed": (await month_state(x["date"][:7])).get("status") == "closed"})
    return out


class ClearAbsenceIn(BaseModel):
    dates: List[str] = Field(min_length=1, max_length=100)


@api.post("/requests/{rid}/clear-absence")
async def clear_absence(rid: str, data: ClearAbsenceIn, user=Depends(admin_only)):
    """المسيّر يلغي مخالفة الغياب (وحدها) في أيام بُرِّر غيابها؛ بقية مخالفات اليوم وخسائره وملاحظته لا تُمس."""
    r = await db.requests.find_one({"id": rid}, {"_id": 0})
    if not r or not await _can_see_request(r, user):
        raise HTTPException(404, "الطلب غير موجود")
    days = [d for d in await excused_absences(r) if d["date"] in data.dates]
    if not days:
        raise HTTPException(400, "لا توجد مخالفة غياب في هذه الأيام")
    for m in {d["date"][:7] for d in days}:
        await month_guard(m, user)
    now, by = now_utc(), user.get("name") or ""
    for d in days:
        key = {"employee_id": r["employee_id"], "date": d["date"]}
        x = await db.violation_logs.find_one(key, {"_id": 0})
        counts = {c: n for c, n in (x.get("counts") or {}).items() if c not in d["codes"]}
        if not counts and not x.get("loss") and not (x.get("note") or "").strip():
            await db.violation_logs.delete_one(key)
            continue
        hist = {"at": now, "by": by, "by_role": user["role"], "counts": counts, "loss": x.get("loss") or 0, "note": x.get("note") or "", "excuse": r["ref"]}
        await db.violation_logs.update_one(key, {"$set": {"counts": counts, "by": by, "by_role": user["role"], "updated_at": now}, "$push": {"history": hist}})
    text = "أُلغيت مخالفة الغياب ليوم: " + "، ".join(d["date"] for d in days)
    msg = {"id": new_id(), "by_id": user["id"], "by_name": by, "by_role": user["role"], "text": text, "at": now, "type": "decision"}
    await db.requests.update_one({"id": rid}, {"$set": {"updated_at": now, "unread_employee": True}, "$push": {"thread": msg}})
    notify(await employee_user_ids([r["employee_id"]]), "قُبل تبرير غيابك", text, f"/request/{rid}")
    return {"ok": True, "cleared": [d["date"] for d in days]}


@api.post("/requests/{rid}/withdraw")
async def withdraw_request(rid: str, user=Depends(current_user)):
    r = await db.requests.find_one({"id": rid}, {"_id": 0})
    if not r or user["role"] != "employee" or r.get("employee_id") != user.get("employee_id"):
        raise HTTPException(404, "الطلب غير موجود")
    if r["status"] != "new":
        raise HTTPException(400, "لا يمكن سحب طلب بُتّ فيه")
    await db.requests.update_one({"id": rid}, {"$set": {"status": "withdrawn", "updated_at": now_utc(), "unread_staff": False}})
    return {"ok": True}


# ------------------------------- المراسلة (عامل ↔ المسؤول المباشر / المسيّر) ---
class ChatSendIn(BaseModel):
    to_user_id: str
    text: str = Field(default="", max_length=2000)
    files: List[FileIn] = []


async def _chat_allowed(user: dict) -> None:
    if user["role"] == "owner":
        raise HTTPException(403, "غير متاح")
    if user["role"] != "admin" and not (await perms_for(user)).get("use_messages"):
        raise HTTPException(403, "المراسلة غير مفعّلة لحسابك")


async def _contact_row(u: dict) -> dict:
    return {"user_id": u["id"], "name": u.get("name") or u.get("email", ""), "role": u["role"], "role_label": ROLE_LABEL.get(u["role"], u["role"])}


@api.get("/chat/contacts")
async def chat_contacts(user=Depends(current_user)):
    await _chat_allowed(user)
    if user["role"] == "employee":
        users = await db.users.find({"role": {"$in": ["admin", "inspector"]}}, {"_id": 0}).to_list(100)
    else:
        users = await db.users.find({"id": {"$ne": user["id"]}}, {"_id": 0}).to_list(2000)
    out = []
    for u in users:
        if u["id"] == user["id"] or (u["role"] == "inspector" and await account_disabled(u)):
            continue
        if user["role"] == "employee" and u["role"] == "inspector" and not await in_scope(u, user.get("employee_id")):
            continue  # العامل يراسل مراقب فريقه فقط
        if u["role"] == "employee" and not await in_scope(user, u.get("employee_id")):
            continue  # مراقب الفريق يراسل عمال فريقه فقط
        if u["role"] == "employee":
            emp = await db.employees.find_one({"id": u.get("employee_id")}, {"_id": 0, "status": 1, "position_id": 1})
            if not emp or emp.get("status") != "active":
                continue
        row = await _contact_row(u)
        if u["role"] == "employee":
            pos = await db.positions.find_one({"id": emp.get("position_id")}, {"_id": 0, "name": 1}) or {}
            row["position_name"] = pos.get("name", "")
        out.append(row)
    out.sort(key=lambda r: (r["role"] == "employee", r["name"]))
    return out


async def _pair(a: dict, b_id: str) -> Optional[dict]:
    ids = sorted([a["id"], b_id])
    return await db.chats.find_one({"pair": ids}, {"_id": 0})


@api.post("/chat/send")
async def chat_send(data: ChatSendIn, user=Depends(current_user)):
    await _chat_allowed(user)
    other = await db.users.find_one({"id": data.to_user_id}, {"_id": 0})
    if not other or other["id"] == user["id"] or await account_disabled(other):
        raise HTTPException(404, "المستلم غير موجود")
    if user["role"] == "employee" and other["role"] not in ("admin", "inspector"):
        raise HTTPException(403, "يمكنك مراسلة مسؤولك المباشر أو المسيّر فقط")
    if user["role"] == "employee" and other["role"] == "inspector" and not await in_scope(other, user.get("employee_id")):
        raise HTTPException(403, "يمكنك مراسلة مراقب فريقك أو المسيّر فقط")
    if other["role"] == "employee" and not await in_scope(user, other.get("employee_id")):
        raise HTTPException(403, "هذا العامل خارج فريقك")
    if other["role"] == "employee":
        emp = await db.employees.find_one({"id": other.get("employee_id")}, {"_id": 0, "status": 1})
        if not emp or emp.get("status") != "active":
            raise HTTPException(404, "المستلم غير موجود")
    if other["role"] != "admin":
        # المستلم المراقب/العامل يجب أن تكون المراسلة مفعّلة له
        if not (await perms_for(other)).get("use_messages"):
            raise HTTPException(403, "المراسلة غير مفعّلة لدى المستلم")
    if not data.text.strip() and not data.files:
        raise HTTPException(400, "اكتب رسالة أو أرفق ملفًا")
    now = now_utc()
    old = await _pair(user, other["id"])
    chat = old or {"id": new_id(), "pair": sorted([user["id"], other["id"]]), "unread": {}, "created_at": now}
    metas = await store_files(db.group_files, chat["id"], data.files)
    msg = {"id": new_id(), "from": user["id"], "text": data.text.strip(), "files": metas, "at": now}
    if not old:
        await db.chats.insert_one(dict(chat))
    await db.chat_messages.insert_one({**msg, "chat_id": chat["id"]})
    await db.chats.update_one({"id": chat["id"]}, {"$set": {"last_at": now, "last_text": _preview(msg), "last_from": user["id"],
                                                          f"names.{user['id']}": user.get("name") or "", f"names.{other['id']}": other.get("name") or "",
                                                          f"roles.{user['id']}": user["role"], f"roles.{other['id']}": other["role"]},
                                           "$inc": {f"unread.{other['id']}": 1}})
    notify([other["id"]], user.get("name") or "رسالة جديدة", _preview(msg), f"/chat/{user['id']}")
    return {"id": msg["id"], "chat_id": chat["id"]}


@api.get("/chat")
async def chat_list(user=Depends(current_user)):
    await _chat_allowed(user)
    items = await db.chats.find({"pair": user["id"]}, {"_id": 0}).sort("last_at", -1).to_list(200)
    out = []
    for c in items:
        oid = next(x for x in c["pair"] if x != user["id"])
        out.append({"id": c["id"], "user_id": oid, "name": (c.get("names") or {}).get(oid, ""), "role": (c.get("roles") or {}).get(oid, ""),
                    "role_label": ROLE_LABEL.get((c.get("roles") or {}).get(oid, ""), ""), "last_text": c.get("last_text", ""),
                    "last_at": c["last_at"].replace(tzinfo=timezone.utc).isoformat() if c.get("last_at") and c["last_at"].tzinfo is None else (c["last_at"].isoformat() if c.get("last_at") else None),
                    "mine": c.get("last_from") == user["id"], "unread": int((c.get("unread") or {}).get(user["id"], 0))})
    return out


@api.get("/chat/with/{other_id}")
async def chat_with(other_id: str, user=Depends(current_user)):
    await _chat_allowed(user)
    other = await db.users.find_one({"id": other_id}, {"_id": 0})
    if not other:
        raise HTTPException(404, "المستخدم غير موجود")
    chat = await _pair(user, other_id)
    msgs = []
    if chat:
        rows = await db.chat_messages.find({"chat_id": chat["id"]}, {"_id": 0}).sort("at", -1).to_list(200)
        rows.reverse()
        msgs = [{"id": m["id"], "mine": m["from"] == user["id"], "text": m["text"], "files": m.get("files", []),
                 "at": (m["at"].replace(tzinfo=timezone.utc) if m["at"].tzinfo is None else m["at"]).isoformat()} for m in rows]
        await db.chats.update_one({"id": chat["id"]}, {"$set": {f"unread.{user['id']}": 0}})
    return {"other": await _contact_row(other), "messages": msgs}


@api.get("/chat/with/{other_id}/files/{fid}")
async def chat_file(other_id: str, fid: str, user=Depends(current_user)):
    await _chat_allowed(user)
    chat = await _pair(user, other_id)
    if not chat:
        raise HTTPException(404, "الملف غير موجود")
    return await read_file(db.group_files, chat["id"], fid)


# ------------------------------- مجموعات المراسلة (مع مرفقات) ---------------
class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    member_ids: List[str] = []


class GroupMembersIn(BaseModel):
    add: List[str] = []
    remove: List[str] = []


class GroupMsgIn(BaseModel):
    text: str = Field(default="", max_length=3000)
    files: List[FileIn] = []


async def _group_staff(user: dict) -> None:
    if user["role"] not in ("admin", "inspector"):
        raise HTTPException(403, "إنشاء المجموعات للمسيّر والمراقب فقط")
    await _chat_allowed(user)


async def _allowed_members(user: dict, ids: List[str]) -> List[str]:
    """أعضاء صالحون: مستخدمو الفرع النشطون، والمراقب لا يضم إلا عمال فريقه والمسيّرين."""
    out = []
    for uid in dict.fromkeys(ids):
        if uid == user["id"]:
            continue
        u = await db.users.find_one({"id": uid}, {"_id": 0})
        if not u:
            continue
        if user["role"] == "inspector" and u["role"] == "employee" and not await in_scope(user, u.get("employee_id")):
            continue
        if user["role"] == "inspector" and u["role"] == "inspector":
            continue
        out.append(uid)
    return out


async def _group_for(user: dict, gid: str) -> dict:
    g = await db.chat_groups.find_one({"id": gid, "members": user["id"]}, {"_id": 0})
    if not g:
        raise HTTPException(404, "المجموعة غير موجودة")
    return g


def _iso(d):
    return (d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d).isoformat() if d else None


@api.post("/groups")
async def group_create(data: GroupIn, user=Depends(current_user)):
    await _group_staff(user)
    members = await _allowed_members(user, data.member_ids)
    if not members:
        raise HTTPException(400, "اختر عضوًا واحدًا على الأقل")
    now = now_utc()
    g = {"id": new_id(), "name": data.name.strip(), "owner": user["id"], "members": [user["id"], *members],
         "unread": {}, "created_at": now, "last_at": now, "last_text": "أُنشئت المجموعة"}
    await db.chat_groups.insert_one(dict(g))
    notify(members, data.name.strip(), "أُضفتَ إلى مجموعة مراسلة", f"/group/{g['id']}")
    return {"id": g["id"]}


@api.get("/groups")
async def group_list(user=Depends(current_user)):
    await _chat_allowed(user)
    items = await db.chat_groups.find({"members": user["id"]}, {"_id": 0}).sort("last_at", -1).to_list(200)
    return [{"id": g["id"], "name": g["name"], "members": len(g["members"]), "last_text": g.get("last_text", ""),
             "last_at": _iso(g.get("last_at")), "unread": int((g.get("unread") or {}).get(user["id"], 0)), "mine": g["owner"] == user["id"]} for g in items]


@api.get("/groups/{gid}")
async def group_get(gid: str, user=Depends(current_user)):
    await _chat_allowed(user)
    g = await _group_for(user, gid)
    users = {u["id"]: u for u in await db.users.find({"id": {"$in": g["members"]}}, {"_id": 0}).to_list(500)}
    for o in await hub_db.owners.find({"id": {"$in": [m for m in g["members"] if m not in users]}}, {"_id": 0}).to_list(20):
        users[o["id"]] = {**o, "role": "admin", "name": o.get("name") or "المسؤول العام"}
    rows = await db.group_messages.find({"group_id": gid}, {"_id": 0}).sort("at", -1).to_list(200)
    rows.reverse()
    await db.chat_groups.update_one({"id": gid}, {"$set": {f"unread.{user['id']}": 0}})
    nm = lambda uid: (users.get(uid) or {}).get("name") or "—"
    return {"id": gid, "name": g["name"], "can_manage": g["owner"] == user["id"] or user["role"] == "admin",
            "members": [{"user_id": u, "name": nm(u), "role_label": ROLE_LABEL.get((users.get(u) or {}).get("role", ""), ""), "owner": u == g["owner"]} for u in g["members"] if u in users],
            "messages": [{"id": m["id"], "mine": m["from"] == user["id"], "from_name": nm(m["from"]), "text": m.get("text", ""), "files": m.get("files", []), "at": _iso(m["at"])} for m in rows]}


@api.post("/groups/{gid}/messages")
async def group_send(gid: str, data: GroupMsgIn, user=Depends(current_user)):
    await _chat_allowed(user)
    g = await _group_for(user, gid)
    text = data.text.strip()
    if not text and not data.files:
        raise HTTPException(400, "اكتب رسالة أو أرفق ملفًا")
    metas = await store_files(db.group_files, gid, data.files)
    now = now_utc()
    await db.group_messages.insert_one({"id": new_id(), "group_id": gid, "from": user["id"], "text": text, "files": metas, "at": now})
    preview = text[:90] or ("📎 " + metas[0]["name"])
    others = [m for m in g["members"] if m != user["id"]]
    await db.chat_groups.update_one({"id": gid}, {"$set": {"last_at": now, "last_text": f"{user.get('name') or ''}: {preview}"},
                                                  "$inc": {f"unread.{m}": 1 for m in others}})
    notify(others, g["name"], f"{user.get('name') or ''}: {preview}", f"/group/{gid}")
    return {"ok": True}


@api.get("/groups/{gid}/files/{fid}")
async def group_file(gid: str, fid: str, user=Depends(current_user)):
    await _chat_allowed(user)
    await _group_for(user, gid)
    return await read_file(db.group_files, gid, fid)


@api.put("/groups/{gid}/members")
async def group_members(gid: str, data: GroupMembersIn, user=Depends(current_user)):
    await _chat_allowed(user)
    g = await _group_for(user, gid)
    if g["owner"] != user["id"] and user["role"] != "admin":
        raise HTTPException(403, "إدارة الأعضاء لمنشئ المجموعة")
    add = await _allowed_members(user, data.add)
    rem = [x for x in data.remove if x != g["owner"]]
    members = [m for m in dict.fromkeys([*g["members"], *add]) if m not in rem]
    await db.chat_groups.update_one({"id": gid}, {"$set": {"members": members}})
    notify(add, g["name"], "أُضفتَ إلى مجموعة مراسلة", f"/group/{gid}")
    return {"ok": True}


@api.delete("/groups/{gid}")
async def group_delete(gid: str, user=Depends(current_user)):
    await _chat_allowed(user)
    g = await _group_for(user, gid)
    if g["owner"] != user["id"] and user["role"] != "admin":
        raise HTTPException(403, "حذف المجموعة لمنشئها")
    await db.chat_groups.delete_one({"id": gid})
    await db.group_messages.delete_many({"group_id": gid})
    await db.group_files.delete_many({"group_id": gid})
    return {"ok": True}


# ------------------------------- وثائق العمال (بروتوكولات) ------------------
# documents {id, title, position_ids:[] (فارغة = كل المناصب), version, pages, active, created_by, created_at, updated_at}
# document_pages {document_id, version, n, data}  صور الصفحات فقط: الملف الأصلي لا يُحفظ ولا يُرسل إلى أحد
# document_acks {document_id, version, employee_id, employee_name, position_name, title, at}   سجل دائم لا يُحذف
# documents.mandatory / ask / quiz:[{id,q,options,correct,hint}]   وثيقة إلزامية: لا يدخل العامل لوحته قبل الاطلاع والإجابة الصحيحة
# document_quiz {document_id, version, employee_id, attempts, last_at, passed_at}
DOC_MAX_PAGES = 30
_pdf_lock = threading.Lock()      # مكتبة PDF لا تقبل الاستعمال المتوازي


def render_pages(f: FileIn) -> List[str]:
    """يحوّل PDF أو صورة إلى صور صفحات JPEG (base64)."""
    try:
        import io
        import pypdfium2 as pdfium
        from PIL import Image, ImageOps
    except ImportError:
        raise HTTPException(503, "مكوّن عرض الوثائق غير مثبَّت على الخادم")
    try:
        raw = base64.b64decode(f.data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "ملف غير صالح")
    if not raw or len(raw) > 2 * MAX_FILE_BYTES:
        raise HTTPException(400, "الملف فارغ أو أكبر من 10 ميغابايت")

    def jpeg(im) -> str:
        im = im.convert("RGB")
        im.thumbnail((1600, 2300))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
        return base64.b64encode(buf.getvalue()).decode()
    try:
        if raw[:5] == b"%PDF-":
            with _pdf_lock:
                pdf = pdfium.PdfDocument(raw)
                try:
                    if len(pdf) > DOC_MAX_PAGES:
                        raise HTTPException(400, f"الوثيقة أطول من {DOC_MAX_PAGES} صفحة")
                    out = []
                    for i in range(len(pdf)):
                        page = pdf[i]
                        out.append(jpeg(page.render(scale=min(3.0, 1500 / max(1.0, page.get_width()))).to_pil()))
                    return out
                finally:
                    pdf.close()
        return [jpeg(ImageOps.exif_transpose(Image.open(io.BytesIO(raw))))]
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "تعذر قراءة الملف: أرسل PDF غير محمي بكلمة سر، أو صورة JPG/PNG")


class DocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    position_ids: List[str] = []
    file: Optional[FileIn] = None          # عند التعديل: ملف جديد = نسخة جديدة تتطلب الاطلاع من جديد


async def _doc_targets(d: dict) -> List[dict]:
    q: dict = {"status": "active"}
    if d.get("position_ids"):
        q["position_id"] = {"$in": d["position_ids"]}
    return await db.employees.find(q, {"_id": 0, "id": 1, "full_name": 1, "position_id": 1}).sort("full_name", 1).to_list(2000)


async def save_document(title: str, position_ids: List[str], pages: Optional[List[str]], by: str, doc_id: Optional[str] = None) -> dict:
    """داخل سياق الفرع: ينشئ وثيقة أو يعدّلها. صفحات جديدة = نسخة جديدة."""
    now = now_utc()
    old = await db.documents.find_one({"id": doc_id}, {"_id": 0}) if doc_id else None
    if doc_id and not old:
        raise HTTPException(404, "الوثيقة غير موجودة")
    d = old or {"id": new_id(), "version": 0, "created_by": by, "created_at": now}
    before = {e["id"] for e in await _doc_targets(old)} if old else set()
    d.update({"title": title.strip(), "position_ids": list(dict.fromkeys(position_ids)), "active": True, "updated_at": now})
    if pages:
        d["version"] += 1
        d["pages"] = len(pages)
        await db.document_pages.insert_many([{"document_id": d["id"], "version": d["version"], "n": i, "data": p} for i, p in enumerate(pages, 1)])
    await db.documents.update_one({"id": d["id"]}, {"$set": d}, upsert=True)
    if pages:
        await db.document_pages.delete_many({"document_id": d["id"], "version": {"$lt": d["version"]}})
    who = [e["id"] for e in await _doc_targets(d) if pages or e["id"] not in before]
    notify(await employee_user_ids(who), "وثيقة جديدة للاطلاع", d["title"], "/documents")
    return d


class QuizQuestion(BaseModel):
    id: Optional[str] = None
    q: str = Field(min_length=3, max_length=300)
    options: List[str] = Field(min_length=2, max_length=5)
    correct: int = Field(ge=0)
    hint: str = Field(default="", max_length=200)      # يظهر عند الخطأ: أين يجد الجواب في الوثيقة


class DocGateIn(BaseModel):
    mandatory: bool = False
    ask: int = Field(default=3, ge=0, le=5)            # عدد الأسئلة المعروضة على العامل من البنك
    quiz: List[QuizQuestion] = Field(default=[], max_length=30)


async def set_document_gate(did: str, data: DocGateIn) -> dict:
    """داخل سياق الفرع. لا يصدر نسخة جديدة: من اطّلع واجتاز لا يُسأل من جديد."""
    d = await db.documents.find_one({"id": did, "active": True}, {"_id": 0})
    if not d:
        raise HTTPException(404, "الوثيقة غير موجودة")
    quiz = []
    for x in data.quiz:
        opts = [o.strip() for o in x.options]
        if not all(opts) or len(set(opts)) != len(opts):
            raise HTTPException(400, f"خيارات فارغة أو مكررة في السؤال: {x.q}")
        if x.correct >= len(opts):
            raise HTTPException(400, f"حدّد الجواب الصحيح للسؤال: {x.q}")
        quiz.append({"id": x.id or new_id(), "q": x.q.strip(), "options": opts, "correct": x.correct, "hint": x.hint.strip()})
    if len({x["id"] for x in quiz}) != len(quiz):
        raise HTTPException(400, "أسئلة مكررة")
    upd = {"mandatory": data.mandatory, "ask": data.ask, "quiz": quiz}
    await db.documents.update_one({"id": did}, {"$set": upd})
    if data.mandatory and not d.get("mandatory"):
        notify(await employee_user_ids([e["id"] for e in await _doc_targets(d)]), "وثيقة إلزامية", f"{d['title']}: اطّلع عليها وأجب عن أسئلتها لدخول لوحتك", "/me")
    return {**d, **upd}


@api.put("/documents/{did}/gate")
async def put_document_gate(did: str, data: DocGateIn, _=Depends(admin_only)):
    d = await set_document_gate(did, data)
    return {"mandatory": d["mandatory"], "ask": d["ask"], "quiz": d["quiz"]}


def _asked(d: dict, eid: str) -> List[dict]:
    """أسئلة هذا العامل: عيّنة ثابتة له في هذه النسخة، وتختلف بين الزملاء."""
    rnd = random.Random(f"{d['id']}:{d['version']}:{eid}")
    quiz = d.get("quiz") or []
    return rnd.sample(quiz, min(int(d.get("ask", 3)), len(quiz)))


async def _doc_state(d: dict, eid: str) -> dict:
    key = {"document_id": d["id"], "version": d["version"], "employee_id": eid}
    a = await db.document_acks.find_one(key, {"_id": 0, "at": 1}) or {}
    z = await db.document_quiz.find_one(key, {"_id": 0}) or {}
    return {"ack_at": a.get("at"), "passed_at": z.get("passed_at"), "attempts": int(z.get("attempts") or 0)}


@api.get("/me/gate")
async def my_gate(user=Depends(current_user)):
    """الوثائق الإلزامية التي تمنع دخول اللوحة. لا تُرسل الإجابات الصحيحة أبدًا. المسيّر غير معني."""
    out = []
    for d in await _my_documents(user) if user["role"] != "admin" else []:
        if not d.get("mandatory"):
            continue
        st, qs = await _doc_state(d, user["employee_id"]), _asked(d, user["employee_id"])
        if st["ack_at"] and (st["passed_at"] or not qs):
            continue
        items = []
        for x in qs if not st["passed_at"] else []:
            opts = [{"k": i, "t": t} for i, t in enumerate(x["options"])]
            random.Random(f"{x['id']}:{user['employee_id']}").shuffle(opts)
            items.append({"id": x["id"], "q": x["q"], "options": opts})
        out.append({"id": d["id"], "title": d["title"], "version": d["version"], "pages": d["pages"], "ack_at": _iso(st["ack_at"]), "quiz": items})
    return {"items": out}


class GateAnswers(BaseModel):
    document_id: str
    version: int
    answers: Dict[str, int]


class GateQuizIn(BaseModel):
    items: List[GateAnswers] = Field(min_length=1, max_length=20)


@api.post("/me/gate/quiz")
async def answer_gate(data: GateQuizIn, user=Depends(current_user)):
    mine = {d["id"]: d for d in await _my_documents(user) if d.get("mandatory")}
    for it in data.items:                      # تحقق كامل قبل أي كتابة
        d = mine.get(it.document_id)
        if not d:
            raise HTTPException(404, "الوثيقة غير موجودة")
        if d["version"] != it.version:
            raise HTTPException(409, "صدرت نسخة جديدة من الوثيقة: اطّلع عليها من جديد")
        if not (await _doc_state(d, user["employee_id"]))["ack_at"]:
            raise HTTPException(400, f"اطّلع أولًا على: {d['title']}")
    wrong, now = [], now_utc()
    for it in data.items:
        d = mine[it.document_id]
        bad = [x for x in _asked(d, user["employee_id"]) if it.answers.get(x["id"]) != x["correct"]]
        wrong += [{"id": x["id"], "hint": x["hint"]} for x in bad]
        key = {"document_id": d["id"], "version": d["version"], "employee_id": user["employee_id"]}
        if not (await _doc_state(d, user["employee_id"]))["passed_at"]:
            await db.document_quiz.update_one(key, {"$inc": {"attempts": 1}, "$set": {"last_at": now, "passed_at": None if bad else now}}, upsert=True)
    return {"passed": not wrong, "wrong": wrong}


@api.get("/documents")
async def list_documents(_=Depends(admin_only)):
    names = {p["id"]: p["name"] for p in await db.positions.find({}, {"_id": 0, "id": 1, "name": 1}).to_list(500)}
    out = []
    for d in await db.documents.find({"active": True}, {"_id": 0}).sort("title", 1).to_list(300):
        acks = {a["employee_id"]: a for a in await db.document_acks.find({"document_id": d["id"], "version": d["version"]}, {"_id": 0}).to_list(3000)}
        tests = {z["employee_id"]: z for z in await db.document_quiz.find({"document_id": d["id"], "version": d["version"]}, {"_id": 0}).to_list(3000)}
        people = [{"employee_id": e["id"], "name": e["full_name"], "position": names.get(e["position_id"], ""), "at": _iso((acks.get(e["id"]) or {}).get("at")),
                   "passed_at": _iso((tests.get(e["id"]) or {}).get("passed_at")), "attempts": int((tests.get(e["id"]) or {}).get("attempts") or 0)} for e in await _doc_targets(d)]
        out.append({"id": d["id"], "title": d["title"], "version": d["version"], "pages": d["pages"], "position_ids": d["position_ids"],
                    "positions": [names[p] for p in d["position_ids"] if p in names], "updated_at": _iso(d["updated_at"]), "people": people,
                    "mandatory": bool(d.get("mandatory")), "ask": int(d.get("ask", 3)), "quiz": d.get("quiz") or []})
    return out


@api.post("/documents")
async def create_document(data: DocumentIn, user=Depends(admin_only)):
    if not data.file:
        raise HTTPException(400, "أرفق ملف الوثيقة (PDF أو صورة)")
    pages = await asyncio.to_thread(render_pages, data.file)
    d = await save_document(data.title, data.position_ids, pages, user.get("name") or "")
    return {"id": d["id"], "version": d["version"], "pages": d["pages"]}


@api.put("/documents/{did}")
async def update_document(did: str, data: DocumentIn, user=Depends(admin_only)):
    pages = await asyncio.to_thread(render_pages, data.file) if data.file else None
    d = await save_document(data.title, data.position_ids, pages, user.get("name") or "", did)
    return {"id": d["id"], "version": d["version"], "pages": d["pages"]}


@api.delete("/documents/{did}")
async def archive_document(did: str, _=Depends(admin_only)):
    res = await db.documents.update_one({"id": did}, {"$set": {"active": False, "updated_at": now_utc()}})      # سجل الاطلاع يبقى
    if not res.matched_count:
        raise HTTPException(404, "الوثيقة غير موجودة")
    return {"ok": True}


async def _my_documents(user: dict) -> List[dict]:
    if not user.get("employee_id"):
        return []
    emp = await db.employees.find_one({"id": user["employee_id"]}, {"_id": 0, "position_id": 1})
    if not emp:
        return []
    return await db.documents.find({"active": True, "$or": [{"position_ids": []}, {"position_ids": emp["position_id"]}]}, {"_id": 0}).sort("title", 1).to_list(300)


@api.get("/me/documents")
async def my_documents(user=Depends(current_user)):
    out = []
    for d in await _my_documents(user):
        a = await db.document_acks.find_one({"document_id": d["id"], "version": d["version"], "employee_id": user["employee_id"]}, {"_id": 0, "at": 1})
        out.append({"id": d["id"], "title": d["title"], "version": d["version"], "pages": d["pages"], "updated_at": _iso(d["updated_at"]), "ack_at": _iso((a or {}).get("at"))})
    return out


@api.get("/documents/{did}/pages/{n}")
async def document_page(did: str, n: int, user=Depends(current_user)):
    d = await db.documents.find_one({"id": did, "active": True}, {"_id": 0}) if user["role"] == "admin" else next((x for x in await _my_documents(user) if x["id"] == did), None)
    p = await db.document_pages.find_one({"document_id": did, "version": d["version"], "n": n}, {"_id": 0}) if d else None
    if not p:
        raise HTTPException(404, "الوثيقة غير موجودة")
    return {"n": n, "version": d["version"], "data": await asyncio.to_thread(trim_page, did, d["version"], n, p["data"])}


@lru_cache(maxsize=60)
def _trim(did: str, version: int, n: int, data: str) -> str:
    import io
    from PIL import Image
    im = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
    box = im.convert("L").point(lambda v: 255 if v < 235 else 0).getbbox()
    if not box:
        return data
    w, h = im.size
    pad, mx, my = round(w * 0.015), round(w * 0.13), round(h * 0.13)      # لا يُقصّ أكثر من 13% من جهة: يبقى حجم الخط متقاربًا بين الصفحات
    cut = (min(max(0, box[0] - pad), mx), min(max(0, box[1] - pad), my), max(min(w, box[2] + pad), w - mx), max(min(h, box[3] + pad), h - my))
    if cut == (0, 0, w, h):
        return data
    buf = io.BytesIO()
    im.crop(cut).save(buf, "JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


def trim_page(did: str, version: int, n: int, data: str) -> str:
    """يقصّ الهوامش البيضاء عند العرض ليكبر النص على الهاتف. الصورة المحفوظة لا تتغير."""
    try:
        return _trim(did, version, n, data)
    except Exception:  # noqa: BLE001 — عند أي خلل تُعرض الصفحة كما هي
        return data


class AckIn(BaseModel):
    version: int


@api.post("/documents/{did}/ack")
async def ack_document(did: str, data: AckIn, user=Depends(current_user)):
    d = next((x for x in await _my_documents(user) if x["id"] == did), None)
    if not d:
        raise HTTPException(404, "الوثيقة غير موجودة")
    if d["version"] != data.version:
        raise HTTPException(409, "صدرت نسخة جديدة من الوثيقة: أعد فتحها ثم أكّد الاطلاع")
    emp = await db.employees.find_one({"id": user["employee_id"]}, {"_id": 0, "full_name": 1, "position_id": 1})
    pos = await db.positions.find_one({"id": emp["position_id"]}, {"_id": 0, "name": 1}) or {}
    key = {"document_id": did, "version": d["version"], "employee_id": user["employee_id"]}
    await db.document_acks.update_one(key, {"$setOnInsert": {**key, "title": d["title"], "employee_name": emp["full_name"], "position_name": pos.get("name", ""), "at": now_utc()}}, upsert=True)
    a = await db.document_acks.find_one(key, {"_id": 0})
    return {"ok": True, "ack_at": _iso(a["at"])}


# ------------------------------- مؤشر المتابعة (تراجع الأداء، الغياب، التأخر) ---
FOLLOWUP_DEFAULTS = {"min_perf": 80.0, "absences": 2, "lates": 5}


class FollowupIn(BaseModel):
    min_perf: float = Field(ge=1, le=100)        # تنبيه إذا نزل أداء الشهر تحت هذه النسبة
    absences: int = Field(ge=1, le=31)
    lates: int = Field(ge=1, le=60)


async def followup_settings() -> dict:
    d = await db.settings.find_one({"id": "followup"}, {"_id": 0, "id": 0}) or {}
    return {k: d.get(k, v) for k, v in FOLLOWUP_DEFAULTS.items()}


async def followup_list(today: date_cls) -> dict:
    """يقارن الفترة نفسها من الشهرين (من اليوم 1 إلى اليوم الحالي) حتى لا يظلم منتصف الشهر أحدًا. للعلم فقط ولا أثر له على المنحة."""
    cfg, params = await followup_settings(), await sheet_params_doc()
    cur = today.isoformat()[:7]
    prev = (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]
    vt = params["violation_types"]
    absent = {t["code"] for t in vt if t["code"] == "absence" or "غياب" in t["label"]}
    late = {t["code"] for t in vt if t["code"] == "late" or "تأخر" in t["label"]} - absent
    agg: dict = {}
    seen_prev = False
    for x in await db.violation_logs.find({"month": {"$in": [cur, prev]}}, {"_id": 0, "employee_id": 1, "date": 1, "month": 1, "counts": 1, "loss": 1}).to_list(20000):
        seen_prev = seen_prev or x["month"] == prev
        if int(x["date"][8:10]) > today.day:
            continue
        a = agg.setdefault((x["employee_id"], x["month"]), {"counts": {}, "loss": 0.0})
        a["loss"] += float(x.get("loss") or 0)
        for c, n in (x.get("counts") or {}).items():
            a["counts"][c] = a["counts"].get(c, 0) + int(n)
    names = {p["id"]: p["name"] for p in await db.positions.find({}, {"_id": 0, "id": 1, "name": 1}).to_list(500)}
    zero = {"counts": {}, "loss": 0.0}

    def q(a):
        return sheet.calc_row(params, {"losses": a["loss"], "vio_items": sheet.vio_items(vt, a["counts"])}, 0, 0)["q"]

    def count(a, codes):
        return sum(a["counts"].get(c, 0) for c in codes)
    out = []
    for e in await db.employees.find({"status": "active"}, {"_id": 0, "id": 1, "full_name": 1, "position_id": 1}).to_list(2000):
        now_, old = agg.get((e["id"], cur), zero), agg.get((e["id"], prev), zero)
        q1, q0, why = q(now_), q(old), []
        if q1 is not None and q1 * 100 < cfg["min_perf"] - 1e-9:
            before = f" (الشهر السابق {q0 * 100:.1f}%)" if seen_prev and q0 is not None else ""
            why.append({"key": "drop", "text": f"الأداء {q1 * 100:.1f}%، أقل من {cfg['min_perf']:g}%{before}"})
        n1, n0 = count(now_, absent), count(old, absent)
        if n1 >= cfg["absences"] or (n0 and n1 > n0):
            why.append({"key": "absence", "text": f"الغياب غير المبرر: {n1} (الشهر السابق {n0})"})
        l1, l0 = count(now_, late), count(old, late)
        if l1 >= cfg["lates"]:
            why.append({"key": "late", "text": f"التأخر: {l1} (الشهر السابق {l0})"})
        if why:
            out.append({"employee_id": e["id"], "name": e["full_name"], "position": names.get(e["position_id"], ""), "q": q1, "q_prev": q0 if seen_prev else None, "reasons": why})
    out.sort(key=lambda x: (-len(x["reasons"]), x["q"] if x["q"] is not None else 1))
    return {"month": cur, "until_day": today.day, "settings": cfg, "rows": out}


@api.get("/followup")
async def get_followup(user=Depends(staff_only)):
    if user["role"] != "admin":
        await require(user, "view_violations")
        await require(user, "view_sheet")
    d = await followup_list(now_utc().astimezone(LOCAL_TZ).date())
    d["rows"] = [r for r in d["rows"] if await in_scope(user, r["employee_id"])]
    return d


@api.put("/followup/settings")
async def put_followup(data: FollowupIn, _=Depends(admin_only)):
    await db.settings.update_one({"id": "followup"}, {"$set": {"id": "followup", **data.model_dump()}}, upsert=True)
    return await followup_settings()


async def remind_followup(now: datetime) -> None:
    """إشعار للمسيّر والمسؤول المباشر عند ظهور سبب جديد لعامل: مرة واحدة لكل سبب في الشهر، ودون أسماء في نص الإشعار."""
    d = await followup_list(now.astimezone(LOCAL_TZ).date())
    n: dict = {}
    for r in d["rows"]:
        fresh = False
        for w in r["reasons"]:
            key = {"employee_id": r["employee_id"], "month": d["month"], "key": w["key"]}
            res = await db.followup_alerts.update_one(key, {"$setOnInsert": {**key, "at": now}}, upsert=True)
            fresh = fresh or bool(res.upserted_id)
        if fresh:
            for u in await staff_ids(True, r["employee_id"]):
                n[u] = n.get(u, 0) + 1
    for u, k in n.items():
        notify([u], "عمال يحتاجون متابعة", f"عدد العمال الذين ظهر لهم تنبيه جديد: {k}", "/violations")


# ------------------------------- Hub (المسؤول العام) ----------------------
ACTIVITIES = {
    "workshop": {"label": "ورشة / إنتاج", "types": None, "positions": [("تجاري", "commercial", None), ("مالية", "finance", None), ("تقطيع", "cutting", None), ("عامل", "pool", 1)]},
    "commercial": {"label": "تجاري", "types": [
        {"id": "commercial", "label": "تجاري", "kind": "rate", "rate": 0.004, "share": 0.4, "base_label": "رقم الأعمال المحصَّل", "unit": "دج"},
        {"id": "pool", "label": "عامل (مجمَّع)", "kind": "pool"}], "positions": [("بائع", "commercial", None), ("أمين مخزن", "pool", 1), ("سائق", "pool", 1)]},
    "services": {"label": "خدمات", "types": [
        {"id": "service", "label": "خدمة", "kind": "rate", "rate": 0.01, "share": 0.4, "base_label": "إيرادات الخدمات", "unit": "دج"},
        {"id": "pool", "label": "عامل (مجمَّع)", "kind": "pool"}], "positions": [("فني / مقدّم خدمة", "service", None), ("مساعد", "pool", 1)]},
    "mirrors": {"label": "مرايا الحمام LED", "types": [
        {"id": "piece", "label": "قطعة منتجة ومركّبة", "kind": "rate", "rate": 0.0, "share": 0.4, "base_label": "عدد القطع المنتجة والمركّبة", "unit": "قطعة"},
        {"id": "pool", "label": "مسؤول (مجمَّع)", "kind": "pool"}], "positions": [("مسؤول ورشة المرايا", "pool", 1), ("عامل تركيب", "piece", None)]},
    "other": {"label": "نشاط آخر", "types": [{"id": "pool", "label": "عامل (مجمَّع)", "kind": "pool"}], "positions": [("موظف", "pool", 1)]},
}


class BranchIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    activity: Literal["workshop", "commercial", "services", "mirrors", "other"] = "other"
    admin_email: str = ""
    admin_password: str = ""
    admin_name: str = "مسيّر الفرع"
    inspector_email: str = ""
    inspector_password: str = ""


class BranchUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    active: Optional[bool] = None
    activity: Optional[Literal["workshop", "commercial", "services", "mirrors", "other"]] = None   # تصنيف فقط، لا يعيد زرع الإعدادات


async def init_branch_db(activity: str, admin: Optional[tuple] = None, inspector: Optional[tuple] = None) -> None:
    """يهيّئ فرعًا جديدًا داخل سياقه: فهارس، معاملات حسب النشاط، مناصب، حسابات."""
    await ensure_indexes()
    preset = ACTIVITIES.get(activity, ACTIVITIES["other"])
    await db.settings.update_one({"id": "global"}, {"$setOnInsert": dict(DEFAULT_SETTINGS)}, upsert=True)
    doc = {"id": "sheet_params"}
    if preset["types"]:
        doc["commission_types"] = sheet.clean_commission_types(preset["types"])
    await db.settings.update_one({"id": "sheet_params"}, {"$setOnInsert": doc}, upsert=True)
    await db.settings.update_one({"id": "migrations"}, {"$set": {"id": "migrations", "violation_logs": True}}, upsert=True)
    if not await db.positions.count_documents({}):
        await db.positions.insert_many([{"id": new_id(), "name": n, "point_value": None, "kpis": [], "perf_type": t, "post_weight": w}
                                        for n, t, w in preset["positions"]])
    for (email, pw, name, role) in ([admin + ("admin",)] if admin else []) + ([inspector + ("inspector",)] if inspector else []):
        if email and pw and not await db.users.find_one({"email": email.strip().lower()}):
            await db.users.insert_one({"id": new_id(), "email": email.strip().lower(), "name": name, "role": role,
                                       "password_hash": hash_pw(pw), "created_at": now_utc()})


# ------------------------------- استيراد الفريق من ملف Excel (للمسؤول العام) ---
class ImportIn(BaseModel):
    data: str                                              # ملف xlsx بصيغة base64
    dry_run: bool = False


IMPORT_COLS = ["الفرع", "نوع نشاط الفرع", "الاسم", "المنصب", "الدور", "نوع العمولة", "دور المنحة", "الوزن", "اسم المستخدم", "كلمة المرور", "يراقب"]
BONUS_ROLES_AR = {"عون تجاري": "commercial", "مسؤول الورشة": "workshop_head", "عون تقطيع": "cutter", "فريق": "team", "": None}


def _parse_import(raw: bytes) -> List[dict]:
    import io
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(raw), data_only=True)
    ws = wb["الحسابات"] if "الحسابات" in wb.sheetnames else wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise HTTPException(400, "الملف فارغ")
    head = [str(c or "").strip() for c in rows[0]]
    miss = [c for c in IMPORT_COLS if c not in head]
    if miss:
        raise HTTPException(400, "أعمدة ناقصة: " + "، ".join(miss))
    ix = {c: head.index(c) for c in IMPORT_COLS}
    out = []
    for r in rows[1:]:
        if not r or not any(r):
            continue
        d = {c: ("" if r[ix[c]] is None else str(r[ix[c]]).strip()) for c in IMPORT_COLS}
        if d["الاسم"] and d["اسم المستخدم"] and d["كلمة المرور"]:
            out.append(d)
    return out


async def _import_branch_rows(rows: List[dict], report: dict, dry: bool) -> None:
    """ينفَّذ داخل سياق الفرع: مناصب، مسيّرون، موظفون، مراقبون."""
    pm = {p["name"]: p for p in await db.positions.find({}, {"_id": 0}).to_list(500)}
    emp_ids: dict = {}
    is_workshop = await branch_activity() == "workshop"
    for d in rows:
        role, uname = d["الدور"], d["اسم المستخدم"].lower()
        if len(d["كلمة المرور"]) < 6:
            report["errors"].append(f"{d['الاسم']}: كلمة المرور أقل من 6 أحرف")
            continue
        if role == "مسيّر":
            if dry:
                continue
            other = await db.users.find_one({"email": uname}, {"_id": 0})
            upd = {"name": d["الاسم"], "role": "admin", "password_hash": hash_pw(d["كلمة المرور"])}
            await db.users.update_one({"email": uname}, {"$set": upd, "$setOnInsert": {"id": new_id(), "email": uname, "created_at": now_utc()}}, upsert=True)
            report["admins_updated" if other else "admins_created"] += 1
            continue
        pname = d["المنصب"] or "موظف"
        wt = float(d["الوزن"]) if d["الوزن"].replace(".", "", 1).isdigit() else None
        ptype = d["نوع العمولة"] or "pool"
        if pname not in pm and not dry:
            doc = {"id": new_id(), "name": pname, "point_value": None, "kpis": [], "perf_type": ptype, "post_weight": wt}
            await db.positions.insert_one(dict(doc))
            pm[pname] = doc
        if dry:
            continue
        brole = BONUS_ROLES_AR.get(d["دور المنحة"]) if is_workshop else None   # أدوار منح الزجاج لفرع الورشة فقط
        emp = await db.employees.find_one({"full_name": d["الاسم"]}, {"_id": 0})
        eid = emp["id"] if emp else new_id()
        await sync_employee_user(eid, d["الاسم"], uname, d["كلمة المرور"], False, [])
        base = {"full_name": d["الاسم"], "email": uname, "position_id": pm[pname]["id"], "perf_type": ptype, "post_weight": wt, "bonus_role": brole, "status": "active"}
        if emp:
            await db.employees.update_one({"id": eid}, {"$set": base})
            report["employees_updated"] += 1
        else:
            await db.employees.insert_one({"id": eid, "phone_enc": enc(""), "hire_date": "", "base_salary_enc": enc(0), "created_at": now_utc(),
                                           "supervisor": False, "supervise_employees": [], "show_bonus_amount": False, **base})
            report["employees_created"] += 1
        emp_ids[d["الاسم"]] = eid
    if dry:
        return
    for d in rows:  # المراقبون بعد إنشاء كل العمال
        if d["الدور"] == "موظف" and d["يراقب"] and d["الاسم"] in emp_ids:
            eid = emp_ids[d["الاسم"]]
            want = [x for n, x in emp_ids.items() if n != d["الاسم"]] if d["يراقب"] == "كل العمال" else [emp_ids[n.strip()] for n in d["يراقب"].split("،") if n.strip() in emp_ids]
            scope = await clean_scope(eid, True, want)
            await sync_employee_user(eid, d["الاسم"], d["اسم المستخدم"].lower(), d["كلمة المرور"], True, scope)
            await db.employees.update_one({"id": eid}, {"$set": {"supervisor": True, "supervise_employees": scope}})
            report["supervisors"] += 1


@hub.post("/import-team")
async def hub_import_team(data: ImportIn, _=Depends(owner_only)):
    import base64 as b64
    try:
        raw = b64.b64decode(data.data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "ملف غير صالح")
    rows = _parse_import(raw)
    by_branch: dict = {}
    for d in rows:
        by_branch.setdefault((d["الفرع"], d["نوع نشاط الفرع"]), []).append(d)
    report = {"branches": [], "admins_created": 0, "admins_updated": 0, "employees_created": 0, "employees_updated": 0, "supervisors": 0, "errors": []}
    # البريد/اسم المستخدم يجب ألا يتكرر بين الفروع
    seen: dict = {}
    for (bname, _a), rs in by_branch.items():
        for d in rs:
            u = d["اسم المستخدم"].lower()
            if u in seen and seen[u] != bname:
                raise HTTPException(400, f"اسم المستخدم {u} مكرر بين فرعين")
            seen[u] = bname
    for (bname, act), rs in by_branch.items():
        if bname == "main":
            b = await hub_db.branches.find_one({"id": "main"}, {"_id": 0})
        else:
            b = await hub_db.branches.find_one({"name": bname}, {"_id": 0})
            if not b and not data.dry_run:
                if act not in ACTIVITIES:
                    raise HTTPException(400, f"نوع نشاط غير معروف: {act}")
                bid = new_id()[:10]
                b = {"id": bid, "name": bname, "activity": act, "db_name": f"{MAIN_DB_NAME}_b_{bid}", "active": True, "created_at": now_utc()}
                await hub_db.branches.insert_one(dict(b))
                with use_branch(b["db_name"]):
                    await init_branch_db(act)
                report["branches"].append(f"أُنشئ فرع: {bname}")
        if not b:
            report["branches"].append(f"سيُنشأ فرع: {bname}")
            continue
        for other in await hub_db.branches.find({"id": {"$ne": b["id"]}}, {"_id": 0}).to_list(200):
            with use_branch(other["db_name"]):
                for d in rs:
                    if await db.users.find_one({"email": d["اسم المستخدم"].lower()}):
                        raise HTTPException(400, f"اسم المستخدم {d['اسم المستخدم']} مستخدم في فرع آخر")
        with use_branch(b["db_name"]):
            await _import_branch_rows(rs, report, data.dry_run)
        report["branches"].append(f"{b['name']}: {len(rs)} صفًا")
    return report


# ------------------------------- المراسلة العامة (عابرة للفروع) -------------
# hub_db: hub_groups {id, name, direct, owner_key, members:[key], info{key:{name,branch,role}}, unread{key:n}, last_at, last_text}
#         hub_messages {id, group_id, from, from_name, text, files, at} · hub_files {id, group_id, name, type, size, data}
# المفتاح: "owner:<id>" للمسؤول العام، و"<branch_id>:<user_id>" لمستخدمي الفروع.
async def hub_principal(request: Request) -> dict:
    payload = decode_token(request)
    if not payload or not payload.get("sub"):
        raise HTTPException(401, "غير مصرح")
    if payload.get("owner"):
        o = await hub_db.owners.find_one({"id": payload["sub"]}, {"_id": 0})
        if not o:
            raise HTTPException(401, "المستخدم غير موجود")
        return {"key": f"owner:{o['id']}", "name": o.get("name") or "المسؤول العام", "is_owner": True, "role": "owner"}
    bid = payload.get("branch") or "main"
    b = await get_branch(bid)
    if not b:
        raise HTTPException(401, "الفرع غير موجود")
    with use_branch(b["db_name"]):
        u = await db.users.find_one({"id": payload["sub"]}, {"_id": 0})
        if not u:
            raise HTTPException(401, "المستخدم غير موجود")
        if await account_disabled(u):
            raise HTTPException(401, "الحساب معطل")
        allowed = u["role"] == "admin" or bool((await perms_for(u)).get("use_messages"))
    if not allowed:
        raise HTTPException(403, "المراسلة غير مفعّلة لحسابك")
    return {"key": f"{bid}:{u['id']}", "name": u.get("name") or u.get("email", ""), "is_owner": False, "role": u["role"],
            "branch": b["name"], "branch_id": bid, "db_name": b["db_name"], "uid": u["id"]}


class HubGroupIn(BaseModel):
    name: str = Field(default="", max_length=80)
    member_keys: List[str] = []


def _hub_notify(keys: List[str], title: str, body: str, gid: str) -> None:
    for k in keys:
        if k.startswith("owner:"):
            continue
        bid, uid = k.split(":", 1)
        b = _branch_cache.get(bid, (0, None))[1]
        if b:
            tok = _branch_db.set(b["db_name"])
            try:
                notify([uid], title, body, f"/group/{gid}?hub=1")
            finally:
                _branch_db.reset(tok)


async def _hub_member(g: dict, me: dict) -> dict:
    if me["key"] not in g["members"]:
        raise HTTPException(404, "المجموعة غير موجودة")
    return g


async def _hub_group(gid: str, me: dict) -> dict:
    g = await hub_db.hub_groups.find_one({"id": gid}, {"_id": 0})
    if not g:
        raise HTTPException(404, "المجموعة غير موجودة")
    return await _hub_member(g, me)


@hub.get("/chat/contacts")
async def hub_chat_contacts(_=Depends(owner_only)):
    out = []
    for b in await hub_db.branches.find({"active": {"$ne": False}}, {"_id": 0}).sort("created_at", 1).to_list(200):
        with use_branch(b["db_name"]):
            pos = {p["id"]: p["name"] for p in await db.positions.find({}, {"_id": 0}).to_list(500)}
            emps = {e["id"]: e for e in await db.employees.find({"status": "active"}, {"_id": 0}).to_list(2000)}
            for u in await db.users.find({}, {"_id": 0}).to_list(3000):
                e = emps.get(u.get("employee_id"))
                if u["role"] == "employee" and not e:
                    continue
                out.append({"key": f"{b['id']}:{u['id']}", "name": u.get("name") or u.get("email", ""), "branch": b["name"],
                            "role_label": ROLE_LABEL.get(u["role"], u["role"]), "position": pos.get((e or {}).get("position_id"), "")})
    return out


@hub.post("/chat/groups")
async def hub_group_create(data: HubGroupIn, request: Request):
    me = await hub_principal(request)
    if not me["is_owner"]:
        raise HTTPException(403, "إنشاء المجموعات للمسؤول العام")
    contacts = {c["key"]: c for c in await hub_chat_contacts()}
    keys = [k for k in dict.fromkeys(data.member_keys) if k in contacts]
    if not keys:
        raise HTTPException(400, "اختر شخصًا واحدًا على الأقل")
    direct = len(keys) == 1 and not data.name.strip()
    if direct:
        ex = await hub_db.hub_groups.find_one({"direct": True, "members": {"$all": [me["key"], keys[0]], "$size": 2}}, {"_id": 0})
        if ex:
            return {"id": ex["id"]}
    name = data.name.strip() or contacts[keys[0]]["name"]
    now = now_utc()
    info = {k: {"name": contacts[k]["name"], "branch": contacts[k]["branch"], "role": contacts[k]["role_label"]} for k in keys}
    info[me["key"]] = {"name": me["name"], "branch": "", "role": "المسؤول العام"}
    g = {"id": new_id(), "name": name, "direct": direct, "owner_key": me["key"], "members": [me["key"], *keys], "info": info,
         "unread": {}, "created_at": now, "last_at": now, "last_text": "أُنشئت المحادثة"}
    await hub_db.hub_groups.insert_one(dict(g))
    _hub_notify(keys, name, "رسالة جديدة من المسؤول العام", g["id"])
    return {"id": g["id"]}


@hub.get("/chat/groups")
async def hub_group_list(request: Request):
    me = await hub_principal(request)
    items = await hub_db.hub_groups.find({"members": me["key"]}, {"_id": 0}).sort("last_at", -1).to_list(300)
    def title(g):
        if g.get("direct") and not me["is_owner"]:
            return "المسؤول العام"
        return g["name"]
    return [{"id": g["id"], "name": title(g), "members": len(g["members"]), "last_text": g.get("last_text", ""), "last_at": _iso(g.get("last_at")),
             "unread": int((g.get("unread") or {}).get(me["key"], 0)), "direct": bool(g.get("direct"))} for g in items]


@hub.get("/chat/groups/{gid}")
async def hub_group_get(gid: str, request: Request):
    me = await hub_principal(request)
    g = await _hub_group(gid, me)
    rows = await hub_db.hub_messages.find({"group_id": gid}, {"_id": 0}).sort("at", -1).to_list(200)
    rows.reverse()
    await hub_db.hub_groups.update_one({"id": gid}, {"$set": {f"unread.{me['key']}": 0}})
    info = g.get("info") or {}
    return {"id": gid, "name": ("المسؤول العام" if g.get("direct") and not me["is_owner"] else g["name"]), "can_manage": me["is_owner"],
            "members": [{"user_id": k, "name": info.get(k, {}).get("name", "—"), "role_label": " · ".join(x for x in (info.get(k, {}).get("role"), info.get(k, {}).get("branch")) if x), "owner": k == g["owner_key"]} for k in g["members"]],
            "messages": [{"id": m["id"], "mine": m["from"] == me["key"], "from_name": m.get("from_name", ""), "text": m.get("text", ""), "files": m.get("files", []), "at": _iso(m["at"])} for m in rows]}


@hub.post("/chat/groups/{gid}/messages")
async def hub_group_send(gid: str, data: GroupMsgIn, request: Request):
    me = await hub_principal(request)
    g = await _hub_group(gid, me)
    text = data.text.strip()
    if not text and not data.files:
        raise HTTPException(400, "اكتب رسالة أو أرفق ملفًا")
    metas = await store_files(hub_db.hub_files, gid, data.files)
    now = now_utc()
    await hub_db.hub_messages.insert_one({"id": new_id(), "group_id": gid, "from": me["key"], "from_name": me["name"], "text": text, "files": metas, "at": now})
    preview = text[:90] or ("📎 " + metas[0]["name"])
    others = [k for k in g["members"] if k != me["key"]]
    await hub_db.hub_groups.update_one({"id": gid}, {"$set": {"last_at": now, "last_text": f"{me['name']}: {preview}"}, "$inc": {f"unread.{k}": 1 for k in others}})
    _hub_notify(others, g["name"], f"{me['name']}: {preview}", gid)
    return {"ok": True}


@hub.get("/chat/groups/{gid}/files/{fid}")
async def hub_group_file(gid: str, fid: str, request: Request):
    me = await hub_principal(request)
    await _hub_group(gid, me)
    return await read_file(hub_db.hub_files, gid, fid)


@hub.put("/chat/groups/{gid}/members")
async def hub_group_members(gid: str, data: GroupMembersIn, _=Depends(owner_only)):
    g = await hub_db.hub_groups.find_one({"id": gid}, {"_id": 0})
    if not g:
        raise HTTPException(404, "المجموعة غير موجودة")
    contacts = {c["key"]: c for c in await hub_chat_contacts()}
    add = [k for k in data.add if k in contacts]
    members = [k for k in dict.fromkeys([*g["members"], *add]) if k not in [x for x in data.remove if x != g["owner_key"]]]
    info = dict(g.get("info") or {})
    for k in add:
        info[k] = {"name": contacts[k]["name"], "branch": contacts[k]["branch"], "role": contacts[k]["role_label"]}
    await hub_db.hub_groups.update_one({"id": gid}, {"$set": {"members": members, "info": info, "direct": False}})
    _hub_notify(add, g["name"], "أُضفتَ إلى مجموعة", gid)
    return {"ok": True}


@hub.delete("/chat/groups/{gid}")
async def hub_group_delete(gid: str, _=Depends(owner_only)):
    await hub_db.hub_groups.delete_one({"id": gid})
    await hub_db.hub_messages.delete_many({"group_id": gid})
    await hub_db.hub_files.delete_many({"group_id": gid})
    return {"ok": True}


@hub.get("/branches")
async def hub_branches(_=Depends(owner_only)):
    return await hub_db.branches.find({}, {"_id": 0, "db_name": 0}).sort("created_at", 1).to_list(200)


@hub.get("/inbox")
async def hub_inbox(status: Optional[str] = None, owner=Depends(owner_only)):
    """مراسلات المسيّر العام: كل الشكاوى والاستفسارات الموجَّهة إليه من كل الفروع في قائمة واحدة."""
    viewer = {**owner, "role": "admin", "is_owner": True}
    items, unread = [], 0
    for b in await hub_db.branches.find({"active": {"$ne": False}}, {"_id": 0}).sort("created_at", 1).to_list(200):
        with use_branch(b["db_name"]):
            q: dict = {"to": "owner"}
            if status:
                q["status"] = status
            for r in await db.requests.find(q, {"_id": 0}).sort("updated_at", -1).to_list(200):
                o = _req_summary(r, viewer)
                o["branch_id"], o["branch_name"] = b["id"], b["name"]
                unread += 1 if o.get("unread") else 0
                items.append(o)
    items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    return {"items": items, "unread": unread, "total": len(items)}


@hub.get("/activities")
async def hub_activities(_=Depends(owner_only)):
    return [{"key": k, "label": v["label"]} for k, v in ACTIVITIES.items()]


@hub.post("/branches")
async def hub_create_branch(data: BranchIn, _=Depends(owner_only)):
    if data.admin_email and len(data.admin_password) < 6:
        raise HTTPException(400, "كلمة مرور المسيّر قصيرة (6 أحرف على الأقل)")
    if data.inspector_email and len(data.inspector_password) < 6:
        raise HTTPException(400, "كلمة مرور المراقب قصيرة (6 أحرف على الأقل)")
    for em in (data.admin_email, data.inspector_email):  # البريد يُستعمل لتحديد الفرع عند الدخول: يجب ألا يتكرر
        if em and (await hub_db.owners.find_one({"email": em.strip().lower()}) or await email_in_any_branch(em.strip().lower())):
            raise HTTPException(400, f"البريد {em} مستخدم في فرع آخر")
    bid = new_id()[:10]
    b = {"id": bid, "name": data.name.strip(), "activity": data.activity, "db_name": f"{MAIN_DB_NAME}_b_{bid}", "active": True, "created_at": now_utc()}
    await hub_db.branches.insert_one(dict(b))
    with use_branch(b["db_name"]):
        await init_branch_db(data.activity, (data.admin_email, data.admin_password, data.admin_name) if data.admin_email else None,
                             (data.inspector_email, data.inspector_password, "المراقب") if data.inspector_email else None)
    b.pop("db_name"); b.pop("_id", None)
    return b


@hub.put("/branches/{bid}")
async def hub_update_branch(bid: str, data: BranchUpdate, _=Depends(owner_only)):
    upd = {k: v for k, v in data.model_dump().items() if v is not None}
    if "name" in upd:
        upd["name"] = upd["name"].strip()
        if not upd["name"]:
            raise HTTPException(400, "اسم الفرع فارغ")
    if bid == "main" and upd.get("active") is False:
        raise HTTPException(400, "لا يمكن تعطيل الفرع الرئيسي")
    res = await hub_db.branches.update_one({"id": bid}, {"$set": upd})
    if not res.matched_count:
        raise HTTPException(404, "الفرع غير موجود")
    forget_branch(bid)
    return {"ok": True}


async def email_in_any_branch(email: str) -> bool:
    for b in await hub_db.branches.find({}, {"_id": 0}).to_list(200):
        with use_branch(b["db_name"]):
            if await db.users.find_one({"email": email}, {"_id": 1}):
                return True
    return False


def _ratio(a, b):
    return (a / b) if (a is not None and b) else None


@hub.get("/overview")
async def hub_overview(month: Optional[str] = None, _=Depends(owner_only)):
    month = month or current_month()
    out = []
    for b in await hub_db.branches.find({"active": {"$ne": False}}, {"_id": 0}).sort("created_at", 1).to_list(200):
        with use_branch(b["db_name"]):
            res = await build_sheet(month)
            vio_days = await db.violation_logs.distinct("date", {"month": month})
            head = sheet_headline(res)
            # المنح الموزعة بحسب النظام المعتمد إن عُيّنت الأدوار، وإلا بحسب جدول الأداء
            # نظام ورشة الزجاج (منح، هدر، كسر) لا يُطبَّق على فرع آخر ولو بقيت فيه أدوار أو أرقام قديمة
            glass = b.get("activity") == "workshop"
            bm = await bonus_month_result(month) if glass else {"rows": [], "inputs": {}, "params": await bonus_params_doc()}
            bonus = bm["total_payable"] if bm["rows"] else head["payable"]
            inp = (await db.bonus_inputs.find_one({"month": month}, {"_id": 0}) or {}) if glass else {}
            waste = bm["waste_ratio"] if (inp.get("glass_consumed") or 0) > 0 else None
            turnover = head["turnover"] if head["turnover"] is not None else (bm["inputs"].get("turnover") or None)
            # كما في نموذج المحاكاة المبسط: الربح قبل المنح = رقم الأعمال × الهامش − الكسر + عائد البقايا
            margin = bm["params"]["gross_margin"]
            breakage = float(inp.get("breakage") or 0)
            profit_before = (turnover * margin - breakage + float(inp.get("offcut_revenue") or 0)) if turnover else None
            profit_after = (profit_before - bonus) if profit_before is not None else None
            out.append({"id": b["id"], "name": b["name"], "activity": b["activity"], "inspections": len(vio_days), **head,
                        "turnover": turnover, "bonus": bonus, "bonus_pct": _ratio(bonus, turnover), "waste_ratio": waste,
                        "profit_before": profit_before, "profit_after": profit_after,
                        "bonus_pct_profit": _ratio(bonus, profit_before), "profit_per_da": _ratio(profit_after, bonus)})
    tot = {k: sum((b.get(k) or 0) for b in out) for k in ("employees", "turnover", "payable", "gap", "violations", "losses", "bonus", "profit_before", "profit_after")}
    tot["bonus_pct"] = _ratio(tot["bonus"], tot["turnover"])
    tot["bonus_pct_profit"] = _ratio(tot["bonus"], tot["profit_before"])
    tot["profit_per_da"] = _ratio(tot["profit_after"], tot["bonus"])
    qs = [b["avg_q"] for b in out if b["avg_q"] is not None]
    tot["avg_q"] = sum(qs) / len(qs) if qs else None
    return {"month": month, "branches": out, "totals": tot}


def week_range(weeks_ago: int, now: Optional[datetime] = None) -> tuple:
    """أسبوع العمل من السبت إلى الجمعة بتوقيت الجزائر. 0 = الأسبوع الجاري، 1 = الأسبوع المنتهي الأخير."""
    today = (now or now_utc()).astimezone(LOCAL_TZ).date()
    start = today - timedelta(days=(today.weekday() - 5) % 7 + 7 * weeks_ago)
    return start, start + timedelta(days=6)


async def weekly_summary(weeks_ago: int, now: Optional[datetime] = None) -> dict:
    now = now or now_utc()
    start, end = week_range(weeks_ago, now)
    prev = start - timedelta(days=7)
    t0 = datetime(start.year, start.month, start.day, tzinfo=LOCAL_TZ).astimezone(timezone.utc)
    month = min(end, now.astimezone(LOCAL_TZ).date()).isoformat()[:7]
    out = []
    for b in await hub_db.branches.find({"active": {"$ne": False}}, {"_id": 0}).sort("created_at", 1).to_list(200):
        with use_branch(b["db_name"]):
            head = sheet_headline(await build_sheet(month))
            labels = {t["code"]: t["label"] for t in (await sheet_params_doc())["violation_types"]}
            cnt: dict = {}
            before, losses, days = 0, 0.0, set()
            for x in await db.violation_logs.find({"date": {"$gte": prev.isoformat(), "$lte": end.isoformat()}}, {"_id": 0, "date": 1, "counts": 1, "loss": 1}).to_list(20000):
                if x["date"] < start.isoformat():
                    before += sum(int(n) for n in (x.get("counts") or {}).values())
                    continue
                days.add(x["date"])
                losses += float(x.get("loss") or 0)
                for c, n in (x.get("counts") or {}).items():
                    cnt[c] = cnt.get(c, 0) + int(n)
            top = max(cnt, key=cnt.get) if cnt else None
            opened = await db.requests.find({"status": "new"}, {"_id": 0, "thread": 0}).to_list(2000)
            out.append({"id": b["id"], "name": b["name"], "avg_q": head["avg_q"], "violations": sum(cnt.values()), "violations_prev": before,
                        "top_violation": {"label": labels.get(top, top), "count": cnt[top]} if top else None, "losses": losses, "inspections": len(days),
                        "requests_new": await db.requests.count_documents({"created_at": {"$gte": t0, "$lt": t0 + timedelta(days=7)}, "kind": {"$ne": "written_inquiry"}}),
                        "pending": sum(1 for r in opened if r["kind"] != "written_inquiry"), "late": sum(1 for r in opened if _late(r, now)),
                        "inquiries_overdue": sum(1 for r in opened if r["kind"] == "written_inquiry" and r.get("due_at") and _aware(r["due_at"]) < now)})
    return {"from": start.isoformat(), "to": end.isoformat(), "month": month, "branches": out,
            "totals": {k: sum(b[k] for b in out) for k in ("violations", "violations_prev", "losses", "inspections", "requests_new", "pending", "late", "inquiries_overdue")}}


@hub.get("/weekly")
async def hub_weekly(weeks_ago: int = 1, _=Depends(owner_only)):
    if not 0 <= weeks_ago <= 52:
        raise HTTPException(400, "أسبوع غير صالح")
    return await weekly_summary(weeks_ago)


async def push_weekly(now: datetime) -> None:
    """إشعار واحد للمسؤول العام عن كل أسبوع منتهٍ (صباح السبت، أو عند أول تشغيل بعده)."""
    key = week_range(1, now)[1].isoformat()
    if await hub_db.settings.find_one({"key": "weekly", "sent": key}, {"_id": 1}):
        return
    d = await weekly_summary(1, now)
    await hub_db.settings.update_one({"key": "weekly"}, {"$set": {"sent": key}}, upsert=True)
    t = d["totals"]
    ranked = sorted((b for b in d["branches"] if b["avg_q"] is not None), key=lambda b: -b["avg_q"])
    body = f"المخالفات {t['violations']} (قبله {t['violations_prev']}) · طلبات معلقة {t['pending']}" + (f" · الأفضل: {ranked[0]['name']}" if ranked else "")
    owners = [o["id"] for o in await hub_db.owners.find({}, {"_id": 0, "id": 1}).to_list(20)]
    subs = {s_["endpoint"]: s_ for s_ in await hub_db.push_subs.find({"user_id": {"$in": owners}}, {"_id": 0}).to_list(50)}
    for b in await hub_db.branches.find({}, {"_id": 0}).to_list(200):      # أجهزة فعّلها المسؤول العام من داخل فرع
        with use_branch(b["db_name"]):
            for s_ in await db.push_subs.find({"user_id": {"$in": owners}}, {"_id": 0}).to_list(50):
                subs.setdefault(s_["endpoint"], s_)
    if VAPID_PUBLIC and VAPID_PRIVATE:
        await _send_hub_subs(list(subs.values()), "ملخص الأسبوع لكل الفروع", body)


async def run_reminders(now: Optional[datetime] = None) -> None:
    now = now or now_utc()
    if not 8 <= now.astimezone(LOCAL_TZ).hour < 20:      # لا إزعاج ليلًا؛ المؤجَّل يُرسل صباحًا
        return
    for b in await hub_db.branches.find({"active": {"$ne": False}}, {"_id": 0}).to_list(200):
        try:
            with use_branch(b["db_name"]):
                await remind_branch(now)
                await remind_followup(now)
        except Exception:  # noqa: BLE001 — خطأ في فرع لا يوقف بقية الفروع
            logger.exception("reminders failed: %s", b["id"])
    await push_weekly(now)


async def reminder_loop() -> None:
    while True:
        await asyncio.sleep(600)
        try:
            await run_reminders()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("reminders failed")


# استيراد وثائق من قرص السيرفر (دون المرور بالإنترنت أو بمستودع الكود): مجلد docs-import داخل مجلد السجلات.
#   manifest.json = {"dry_run": bool, "items": [{"file", "title", "branch_ids": [...], "position_names": [...]}]}
#   النتيجة في report.json (فروع ومناصب وأعداد فقط، بلا أسماء عمال). يُنفَّذ البيان مرة واحدة ثم تُحذف ملفاته.
def docs_import_dir() -> Optional[Path]:
    custom = os.environ.get("DOCS_IMPORT_DIR")
    if custom:
        return Path(custom)
    logs = ROOT_DIR.parent.parent / "logs"
    return logs / "docs-import" if logs.is_dir() else None


async def import_documents(folder: Path) -> Optional[dict]:
    import json
    man = folder / "manifest.json"
    if not man.is_file():
        return None
    rep: dict = {"at": now_utc().isoformat(), "items": []}
    try:
        data = json.loads(man.read_text(encoding="utf-8-sig"))
        rep["dry_run"] = bool(data.get("dry_run"))
        items = data.get("items") or []
        for it in items if not rep["dry_run"] else []:
            row = {"title": it.get("title"), "branch_ids": it.get("branch_ids")}
            try:
                path = folder / Path(str(it["file"])).name          # داخل المجلد فقط
                if not it.get("position_names"):
                    raise HTTPException(400, "حدّد المناصب")
                f = FileIn(name=path.name, data=base64.b64encode(path.read_bytes()).decode())
                row["published"] = await hub_publish_document(HubDocumentIn(title=it["title"], branch_ids=it["branch_ids"], position_names=it["position_names"], file=f), {"name": "المسيّر العام"})
                path.unlink()
            except HTTPException as exc:
                row["error"] = exc.detail
            except Exception as exc:  # noqa: BLE001
                row["error"] = f"{type(exc).__name__}: {exc}"
            rep["items"].append(row)
        rep["gates"] = []
        for g in data.get("gates") or []:              # {"title", "mandatory", "ask", "quiz", "branch_ids"?}: الإلزام والأسئلة لوثيقة منشورة
            row = {"title": g.get("title"), "branches": []}
            try:
                body = DocGateIn(mandatory=g.get("mandatory", True), ask=g.get("ask", 3), quiz=g.get("quiz") or [])
                for b in await hub_db.branches.find({"active": {"$ne": False}}, {"_id": 0}).to_list(200):
                    if g.get("branch_ids") and b["id"] not in g["branch_ids"]:
                        continue
                    with use_branch(b["db_name"]):
                        for d in await db.documents.find({"active": True, "title": g["title"]}, {"_id": 0}).to_list(20):
                            if not rep["dry_run"]:
                                await set_document_gate(d["id"], body)
                            row["branches"].append({"branch": b["name"], "employees": len(await _doc_targets(d)), "questions": len(body.quiz)})
                if not row["branches"]:
                    row["error"] = "لا توجد وثيقة منشورة بهذا العنوان"
            except HTTPException as exc:
                row["error"] = exc.detail
            except Exception as exc:  # noqa: BLE001
                row["error"] = f"{type(exc).__name__}: {exc}"
            rep["gates"].append(row)
        rep["branches"] = []
        for b in await hub_db.branches.find({"active": {"$ne": False}}, {"_id": 0}).sort("created_at", 1).to_list(200):
            with use_branch(b["db_name"]):
                pos = [{"name": p["name"], "employees": await db.employees.count_documents({"position_id": p["id"], "status": "active"})} for p in await db.positions.find({}, {"_id": 0}).to_list(500)]
                docs = [{"title": d["title"], "version": d["version"], "positions": len(d["position_ids"])} for d in await db.documents.find({"active": True}, {"_id": 0}).to_list(300)]
            rep["branches"].append({"id": b["id"], "name": b["name"], "activity": b.get("activity"), "positions": pos, "documents": docs})
    except Exception as exc:  # noqa: BLE001
        rep["error"] = f"{type(exc).__name__}: {exc}"
    man.replace(folder / "manifest.done.json")
    (folder / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


async def docs_import_loop() -> None:
    folder = docs_import_dir()
    if not folder:
        return
    while True:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            await import_documents(folder)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("docs import failed")
        await asyncio.sleep(30)


class HubDocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    branch_ids: List[str] = Field(min_length=1)
    position_names: List[str] = []          # فارغة = كل المناصب
    file: FileIn


@hub.get("/documents/options")
async def hub_document_options(_=Depends(owner_only)):
    out = []
    for b in await hub_db.branches.find({"active": {"$ne": False}}, {"_id": 0}).sort("created_at", 1).to_list(200):
        with use_branch(b["db_name"]):
            out.append({"id": b["id"], "name": b["name"], "positions": sorted({p["name"].strip() for p in await db.positions.find({}, {"_id": 0, "name": 1}).to_list(500)}),
                        "documents": [{"title": d["title"], "version": d["version"]} for d in await db.documents.find({"active": True}, {"_id": 0}).sort("title", 1).to_list(300)]})
    return out


@hub.post("/documents")
async def hub_publish_document(data: HubDocumentIn, owner=Depends(owner_only)):
    """ينشر الوثيقة في كل فرع مختار، مطابقًا المناصب بالاسم. العنوان نفسه في الفرع = نسخة جديدة منه لا وثيقة مكرَّرة."""
    want = {n.strip() for n in data.position_names}
    plan = []
    for bid in dict.fromkeys(data.branch_ids):
        b = await hub_db.branches.find_one({"id": bid}, {"_id": 0})
        if not b:
            raise HTTPException(404, "الفرع غير موجود")
        with use_branch(b["db_name"]):
            ids = [p["id"] for p in await db.positions.find({}, {"_id": 0, "id": 1, "name": 1}).to_list(500) if p["name"].strip() in want]
        if want and not ids:       # وإلا لصارت القائمة الفارغة «كل المناصب»
            raise HTTPException(400, f"لا يوجد أي من هذه المناصب في فرع {b['name']}")
        plan.append((b, ids))
    pages = await asyncio.to_thread(render_pages, data.file)
    out = []
    for b, ids in plan:
        with use_branch(b["db_name"]):
            old = await db.documents.find_one({"title": data.title.strip(), "active": True}, {"_id": 0, "id": 1})
            d = await save_document(data.title, ids, pages, owner.get("name") or "", (old or {}).get("id"))
            out.append({"branch": b["name"], "version": d["version"], "employees": len(await _doc_targets(d))})
    return out


@hub.get("/owners")
async def hub_owners(_=Depends(owner_only)):
    return await hub_db.owners.find({}, {"_id": 0, "password_hash": 0}).to_list(50)

# ------------------------------- Seed -------------------------------------


async def seed():
    admin_email = os.environ["ADMIN_EMAIL"].lower()
    admin = await db.users.find_one({"email": admin_email})
    if not admin:
        await db.users.insert_one({"id": new_id(), "email": admin_email, "name": "المسير العام", "role": "admin",
                                   "password_hash": hash_pw(os.environ["ADMIN_PASSWORD"]), "created_at": now_utc()})
    elif not bcrypt.checkpw(os.environ["ADMIN_PASSWORD"].encode(), admin["password_hash"].encode()):
        await db.users.update_one({"email": admin_email}, {"$set": {"password_hash": hash_pw(os.environ["ADMIN_PASSWORD"])}})
    insp_email = (os.environ.get("INSPECTOR_EMAIL") or "").lower()  # المراقب صلاحية تُمنح لموظف؛ لا حساب مشترك افتراضي
    if insp_email and not await db.users.find_one({"email": insp_email}):
        await db.users.insert_one({"id": new_id(), "email": insp_email, "name": "المراقب", "role": "inspector",
                                   "password_hash": hash_pw(os.environ.get("INSPECTOR_PASSWORD", "Inspector@123")), "created_at": now_utc()})
    if not await db.settings.find_one({"id": "global"}):
        await db.settings.insert_one(dict(DEFAULT_SETTINGS))
    if await db.positions.count_documents({}):
        return
    positions = [
        {"id": new_id(), "name": "تجاري", "perf_type": "commercial", "post_weight": None, "point_value": None, "kpis": [
            {"id": new_id(), "name": "رقم المبيعات اليومي", "weight": 50, "target": 40000, "unit": "دج"},
            {"id": new_id(), "name": "عدد الزبائن المخدومين", "weight": 30, "target": 25, "unit": "زبون"},
            {"id": new_id(), "name": "الانضباط والحضور", "weight": 20, "target": 1, "unit": "يوم"}]},
        {"id": new_id(), "name": "مالية", "perf_type": "finance", "post_weight": None, "point_value": None, "kpis": [
            {"id": new_id(), "name": "دقة الصندوق", "weight": 40, "target": 100, "unit": "%"},
            {"id": new_id(), "name": "عدد العمليات", "weight": 35, "target": 120, "unit": "عملية"},
            {"id": new_id(), "name": "الانضباط والحضور", "weight": 25, "target": 1, "unit": "يوم"}]},
        {"id": new_id(), "name": "تقطيع", "perf_type": "cutting", "post_weight": None, "point_value": None, "kpis": [
            {"id": new_id(), "name": "عدد القطع المنجزة", "weight": 50, "target": 200, "unit": "قطعة"},
            {"id": new_id(), "name": "جودة القص (بدون عيوب)", "weight": 30, "target": 100, "unit": "%"},
            {"id": new_id(), "name": "الانضباط والحضور", "weight": 20, "target": 1, "unit": "يوم"}]},
        {"id": new_id(), "name": "عامل", "perf_type": "pool", "post_weight": 1, "point_value": None, "kpis": [
            {"id": new_id(), "name": "الانضباط والحضور", "weight": 100, "target": 1, "unit": "يوم"}]},
    ]
    await db.positions.insert_many([dict(p) for p in positions])
    types = [
        {"id": new_id(), "name": "تأخر عن موعد العمل", "deduction_type": "points", "value": 2, "active": True},
        {"id": new_id(), "name": "غياب غير مبرر", "deduction_type": "percent", "value": 10, "active": True},
        {"id": new_id(), "name": "مغادرة قبل الوقت", "deduction_type": "points", "value": 2, "active": True},
        {"id": new_id(), "name": "عدم ارتداء الزي الرسمي", "deduction_type": "points", "value": 1, "active": True},
        {"id": new_id(), "name": "عجز في الصندوق", "deduction_type": "amount", "value": 500, "active": True},
        {"id": new_id(), "name": "سوء معاملة الزبون", "deduction_type": "percent", "value": 5, "active": True},
    ]
    await db.infraction_types.insert_many([dict(t) for t in types])
    # الموظفون كما في جدول الأداء المعتمد: (الاسم، الهاتف، البريد، المنصب، الراتب، نوع الأداء، وزن المنصب)
    emps_spec = [("أحمد (تجاري)", "0550123456", "employee@company.dz", 0, 45000, "commercial", None),
                 ("محمد (تجاري)", "0661234567", None, 0, 42000, "commercial", None),
                 ("عمر (مالية)", "0770345678", None, 1, 45000, "finance", None),
                 ("يوسف (تقطيع)", "0555987654", None, 2, 40000, "cutting", None),
                 ("عادل (تقطيع)", "0555111222", None, 2, 40000, "cutting", None),
                 ("عون الصقل (عامل)", "0555333444", None, 3, 38000, "pool", 1),
                 ("السائق (عامل)", "0555555666", None, 3, 38000, "pool", 1),
                 ("عون الشحن (عامل)", "0555777888", None, 3, 38000, "pool", 1)]
    sheet_sample = [  # (النظافة، الاحترام، الخسائر، الأيام، الأساس) — من أمثلة ملف Excel
        (0.9, "نعم", 0, 0, 1500000), (1, "نعم", 0, 0, 2500000), (1, "نعم", 0, 0, 1500000),
        (0.8, "نعم", 0, 1, 450), (1, "نعم", 0, 0, 380), (0.95, "نعم", 6000, 1, None),
        (1, "نعم", 0, 0, None), (0.9, "لا", 12000, 2, None)]
    import random
    rnd = random.Random(7)
    today = date_cls.today()
    month = current_month()
    await db.sheet_months.update_one({"month": month}, {"$set": {"month": month, "turnover": 4000000.0}}, upsert=True)
    for (name, phone, email, pi, sal, ptype, pweight), sm in zip(emps_spec, sheet_sample):
        eid = new_id()
        await db.employees.insert_one({"id": eid, "full_name": name, "phone_enc": enc(phone), "email": email,
                                       "position_id": positions[pi]["id"], "hire_date": "2023-03-01",
                                       "base_salary_enc": enc(sal), "status": "active", "perf_type": ptype,
                                       "post_weight": pweight, "created_at": now_utc()})
        await db.sheet_entries.insert_one({"employee_id": eid, "month": month, "base": sm[4], "updated_at": now_utc()})
        if sm[3] >= 1 or sm[2] > 0:
            await db.violation_logs.insert_one({"id": new_id(), "employee_id": eid, "date": f"{month}-01", "month": month,
                                                "counts": {"late": int(sm[3])} if sm[3] >= 1 else {}, "loss": float(sm[2]),
                                                "note": "", "updated_at": now_utc()})
        if email:
            await sync_employee_user(eid, name, email, os.environ.get("EMPLOYEE_DEMO_PASSWORD", "Employee@123"))
        for back in range(min(today.day - 1, 10), -1, -1):
            d = (today - timedelta(days=back)).isoformat()
            for k in positions[pi]["kpis"]:
                f = rnd.uniform(0.7, 1.15)
                ach = 1 if k["unit"] == "يوم" and rnd.random() > 0.1 else (0 if k["unit"] == "يوم" else round(k["target"] * f))
                await db.performance_entries.insert_one({"id": new_id(), "employee_id": eid, "date": d, "kpi_id": k["id"],
                                                         "target": k["target"], "achieved": min(ach, k["target"] * 1.2) if k["unit"] == "%" else ach})
            if rnd.random() < 0.2:
                await db.infractions.insert_one({"id": new_id(), "employee_id": eid, "type_id": rnd.choice(types)["id"],
                                                 "date": d, "note": "", "created_at": now_utc()})


app.include_router(api)
app.include_router(hub)
app.add_middleware(CORSMiddleware, allow_credentials=True, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")


async def migrate_branch() -> None:
    """ترحيل بيانات النسخة السابقة داخل فرع (مرة واحدة): سجل المخالفات الشهري → تفتيشات بتواريخ، والخسائر اليدوية → سجلات خسائر."""
    flags = await db.settings.find_one({"id": "migrations"}, {"_id": 0}) or {}
    if not flags.get("violation_logs"):
        for v in await db.violation_entries.find({}, {"_id": 0}).to_list(20000):
            fd = v.get("follow_date") or ""
            d = fd if fd.startswith(v["month"]) and len(fd) == 10 else f"{v['month']}-01"
            await db.violation_logs.update_one({"employee_id": v["employee_id"], "date": d}, {
                "$set": {"month": d[:7], "counts": v.get("counts") or {}, "note": v.get("note", ""), "updated_at": now_utc()},
                "$setOnInsert": {"id": new_id(), "loss": 0.0}}, upsert=True)
        for e in await db.sheet_entries.find({"losses": {"$gt": 0}}, {"_id": 0}).to_list(20000):
            d = f"{e['month']}-01"
            await db.violation_logs.update_one({"employee_id": e["employee_id"], "date": d}, {
                "$inc": {"loss": float(e["losses"])},
                "$setOnInsert": {"id": new_id(), "month": e["month"], "counts": {}, "note": "رصيد خسائر سابق"}}, upsert=True)
        await db.sheet_entries.update_many({}, {"$unset": {"losses": "", "hygiene": "", "respect": "", "days": ""}})
        await db.settings.update_one({"id": "migrations"}, {"$set": {"id": "migrations", "violation_logs": True}}, upsert=True)
    # مناصب قديمة بلا نوع عمولة: يُستنتج من موظفيها
    for p in await db.positions.find({"perf_type": {"$exists": False}}, {"_id": 0}).to_list(500):
        emps = await db.employees.find({"position_id": p["id"]}, {"_id": 0, "perf_type": 1, "post_weight": 1}).to_list(500)
        types = [e.get("perf_type", "pool") for e in emps]
        pt = max(set(types), key=types.count) if types else "pool"
        ws = [e.get("post_weight") for e in emps if e.get("post_weight") is not None]
        await db.positions.update_one({"id": p["id"]}, {"$set": {"perf_type": pt, "post_weight": ws[0] if ws else None}})


async def clean_foreign_defaults() -> None:
    """مرة واحدة لكل فرع غير الورشة: ينزع قوالب ورشة الزجاج (مالية/تقطيع) التي بقيت بقيمها الأصلية ولم يستعملها أحد."""
    flags = await db.settings.find_one({"id": "migrations"}, {"_id": 0}) or {}
    if flags.get("foreign_defaults") or await branch_activity() == "workshop":
        return
    removed: dict = {"positions": [], "commission_types": []}
    for name, ptype in (("مالية", "finance"), ("تقطيع", "cutting")):
        for p in await db.positions.find({"name": name, "perf_type": ptype}, {"_id": 0}).to_list(20):
            if not p.get("kpis") and not await db.employees.count_documents({"position_id": p["id"]}):
                removed["positions"].append(p)
                await db.positions.delete_one({"id": p["id"]})
    doc = await db.settings.find_one({"id": "sheet_params"}, {"_id": 0}) or {}
    if doc.get("commission_types"):
        used = await _types_in_use()
        orig = {t["id"]: t for t in sheet.clean_commission_types(sheet.DEFAULT_COMMISSION_TYPES) if t["id"] in ("finance", "cutting")}
        cur = sheet.clean_commission_types(doc["commission_types"])
        removed["commission_types"] = [t for t in cur if t["id"] not in used and t == orig.get(t["id"])]
        if removed["commission_types"]:
            await db.settings.update_one({"id": "sheet_params"}, {"$set": {"commission_types": [t for t in cur if t not in removed["commission_types"]]}})
    if removed["positions"] or removed["commission_types"]:
        await db.settings.update_one({"id": "removed_defaults"}, {"$set": {"id": "removed_defaults", **removed, "at": now_utc()}}, upsert=True)
    await db.settings.update_one({"id": "migrations"}, {"$set": {"id": "migrations", "foreign_defaults": True}}, upsert=True)


async def bootstrap_hub() -> None:
    await hub_db.branches.create_index("id", unique=True)
    await hub_db.owners.create_index("email", unique=True)
    if not await hub_db.branches.find_one({"id": "main"}):
        await hub_db.branches.insert_one({"id": "main", "name": os.environ.get("MAIN_BRANCH_NAME", "الورشة"), "activity": "workshop",
                                          "db_name": MAIN_DB_NAME, "active": True, "created_at": now_utc()})
    email = os.environ.get("OWNER_EMAIL", "owner@company.dz").strip().lower()
    pw = os.environ.get("OWNER_PASSWORD", "Owner@123456")
    owner = await hub_db.owners.find_one({"email": email})
    if not owner:
        await hub_db.owners.insert_one({"id": new_id(), "email": email, "name": "المسؤول العام", "password_hash": hash_pw(pw), "created_at": now_utc()})
    elif os.environ.get("OWNER_PASSWORD") and not bcrypt.checkpw(pw.encode(), owner["password_hash"].encode()):
        await hub_db.owners.update_one({"email": email}, {"$set": {"password_hash": hash_pw(pw)}})


@app.on_event("startup")
async def startup():
    await bootstrap_hub()
    await ensure_vapid()
    for b in await hub_db.branches.find({}, {"_id": 0}).to_list(200):
        with use_branch(b["db_name"]):
            await ensure_indexes()
            await migrate_branch()
            await clean_foreign_defaults()
    with use_branch(MAIN_DB_NAME):
        await seed()
    app.state.close_task = asyncio.create_task(auto_close_loop())
    app.state.remind_task = asyncio.create_task(reminder_loop())
    app.state.import_task = asyncio.create_task(docs_import_loop())


@app.on_event("shutdown")
async def shutdown_db_client():
    for name in ("close_task", "remind_task", "import_task"):
        t = getattr(app.state, name, None)
        if t:
            t.cancel()
    client.close()
