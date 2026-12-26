import NetInfo from "@react-native-community/netinfo";

import { storage } from "@/src/utils/storage";

const BASE = `${process.env.EXPO_PUBLIC_BACKEND_URL}/api`;
const TOKEN_KEY = "auth_token";
const BRANCH_KEY = "active_branch";
const OUTBOX_KEY = "outbox_v1";
const CACHE_PREFIX = "cache_v2_";

let token: string | null = null;
let branchId: string | null = null;
let onUnauthorized: (() => void) | null = null;

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}
export class NetworkError extends Error {}

/** نطاق البيانات المحلية = المستخدم + الفرع، حتى لا تظهر بيانات فرع (أو تُرسل كتاباته المؤجَّلة) في فرع آخر. */
function scope(): string {
  let p: any = {};
  try {
    p = JSON.parse(atob((token ?? "").split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
  } catch {}
  return `${p.sub ?? "-"}@${branchId ?? p.branch ?? "-"}`;
}

export function uid() {
  return Date.now().toString(16) + Math.random().toString(16).slice(2, 12);
}

export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn;
}
export async function loadToken() {
  token = (await storage.secureGet(TOKEN_KEY, null)) as string | null;
  return token;
}
export async function setToken(t: string | null) {
  token = t;
  if (t) await storage.secureSet(TOKEN_KEY, t);
  else await storage.secureRemove(TOKEN_KEY);
  await notifyOutbox();
}

export const getBranchId = () => branchId;
export async function loadBranch() {
  branchId = ((await storage.getItem(BRANCH_KEY, null)) as string | null) || null;
  return branchId;
}
/** المسؤول العام يدخل فرعًا: كل الطلبات التالية تحمل ترويسة X-Branch. */
export async function setBranchId(id: string | null) {
  branchId = id;
  if (id) await storage.setItem(BRANCH_KEY, id);
  else await storage.removeItem(BRANCH_KEY);
  await notifyOutbox();
}

// الطلبات الأولى (عند فتح الصفحة مباشرة) تنتظر تحميل الرمز والفرع المحفوظين حتى لا تُرسل بلا ترويسات
const initDone: Promise<unknown> = Promise.all([loadToken(), loadBranch()]).catch(() => {});

async function raw(method: string, path: string, body?: unknown) {
  await initDone;
  let res: Response;
  try {
    res = await fetch(BASE + path, {
      method,
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(branchId ? { "X-Branch": branchId } : {}) },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new NetworkError("لا يوجد اتصال بالإنترنت");
  }
  const data = await res.json().catch(() => null);
  if (res.status === 401 && token && !path.startsWith("/auth/login")) {
    await setToken(null);
    onUnauthorized?.();
  }
  if (!res.ok) {
    const d = data?.detail;
    const msg = typeof d === "string" ? d : Array.isArray(d) ? "بيانات غير صالحة، تحقق من الحقول" : "حدث خطأ غير متوقع";
    throw new ApiError(msg, res.status);
  }
  return data;
}

export const api = {
  get: (p: string) => raw("GET", p),
  post: (p: string, b?: unknown) => raw("POST", p, b ?? {}),
  put: (p: string, b: unknown) => raw("PUT", p, b),
  del: (p: string) => raw("DELETE", p),
};

// ---- read cache (offline-first reads) ----
const cacheKey = (path: string, sc = scope()) => `${CACHE_PREFIX}${sc}_${path}`;
export async function setCache(path: string, data: unknown, key = cacheKey(path)) {
  await storage.setItem(key, JSON.stringify(data));
}
export async function getCached<T = any>(path: string): Promise<{ data: T; offline: boolean }> {
  await initDone;
  const key = cacheKey(path);   // يُثبَّت قبل الطلب: قد يتغيّر الفرع أثناء انتظار الرد
  try {
    const data = await raw("GET", path);
    await setCache(path, data, key);
    return { data, offline: false };
  } catch (e) {
    if (e instanceof NetworkError) {
      const c = (await storage.getItem(key, null)) as string | null;
      if (c) return { data: JSON.parse(c), offline: true };
    }
    throw e;
  }
}

// ---- outbox (offline-first writes, replayed in order) ----
type Op = { id: string; method: string; path: string; body?: unknown; scope?: string };
const outboxListeners = new Set<(n: number) => void>();
const onlineListeners = new Set<(o: boolean) => void>();
let online = true;

async function getOutbox(): Promise<Op[]> {
  const s = (await storage.getItem(OUTBOX_KEY, "[]")) as string;
  try {
    return JSON.parse(s || "[]");
  } catch {
    return [];
  }
}
const mine = (o: Op) => !o.scope || o.scope === scope();
async function notifyOutbox() {
  if (!outboxListeners.size) return;
  const n = (await getOutbox()).filter(mine).length;
  outboxListeners.forEach((l) => l(n));
}
async function saveOutbox(ops: Op[]) {
  await storage.setItem(OUTBOX_KEY, JSON.stringify(ops));
  const n = ops.filter(mine).length;
  outboxListeners.forEach((l) => l(n));
}

export async function mutate(method: string, path: string, body?: unknown): Promise<{ queued: boolean; data?: any }> {
  await initDone;
  const sc = scope();
  const pending = await getOutbox();
  if (!pending.some(mine)) {
    try {
      return { queued: false, data: await raw(method, path, body) };
    } catch (e) {
      if (!(e instanceof NetworkError)) throw e;
    }
  }
  await saveOutbox([...(await getOutbox()), { id: uid(), method, path, body, scope: sc }]);
  return { queued: true };
}

let flushing = false;
export async function flushOutbox() {
  if (flushing || !token) return;
  flushing = true;
  try {
    for (;;) {
      const op = (await getOutbox()).find(mine);   // ما سُجّل في فرع آخر يبقى محفوظًا إلى حين الدخول إليه
      if (!op) break;
      try {
        await raw(op.method, op.path, op.body);
      } catch (e) {
        if (e instanceof NetworkError) break;
        // server rejected the op (e.g. deleted record) – drop it so the queue keeps moving
      }
      await saveOutbox((await getOutbox()).filter((o) => o.id !== op.id));
    }
  } finally {
    flushing = false;
  }
}

export function subscribeOutbox(fn: (n: number) => void) {
  outboxListeners.add(fn);
  getOutbox().then((o) => fn(o.filter(mine).length));
  return () => {
    outboxListeners.delete(fn);
  };
}
export function subscribeOnline(fn: (o: boolean) => void) {
  onlineListeners.add(fn);
  fn(online);
  return () => {
    onlineListeners.delete(fn);
  };
}

NetInfo.addEventListener((s) => {
  const next = s.isConnected !== false;
  if (next !== online) {
    online = next;
    onlineListeners.forEach((l) => l(online));
  }
  if (next) flushOutbox();
});
