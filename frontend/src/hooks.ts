import { useFocusEffect } from "expo-router";
import { useCallback, useEffect, useState } from "react";

import { api, getCached } from "@/src/api";

export function useApi<T = any>(path: string | null) {
  const [data, setData] = useState<T | undefined>(undefined);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [offline, setOffline] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(
    async (isRefresh = false) => {
      if (!path) return;
      if (isRefresh) setRefreshing(true);
      try {
        const r = await getCached<T>(path);
        setData(r.data);
        setOffline(r.offline);
        setError(null);
      } catch (e: any) {
        setError(e?.message || "حدث خطأ");
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [path],
  );

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load]),
  );

  return { data, setData, loading: loading && data === undefined, error, offline, refreshing, refresh: () => load(true), reload: load };
}

/** الرقم الصغير على أيقونة التطبيق المثبّت (Badging API)؛ الصفر يمسحه. */
function setAppBadge(n: number) {
  try {
    const nav: any = typeof navigator !== "undefined" ? navigator : null;
    if (!nav) return;
    if (n > 0 && nav.setAppBadge) nav.setAppBadge(n);
    else if (nav.clearAppBadge) nav.clearAppBadge();
  } catch {}
}

/** عدّاد الرسائل والطلبات غير المقروءة (يُحدَّث كل 30 ثانية). */
export function useInboxSummary(enabled: boolean) {
  const [s, setS] = useState<{ requests: number; chat: number; announcements: number; total: number }>({ requests: 0, chat: 0, announcements: 0, total: 0 });
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    const hidden = () => typeof document !== "undefined" && document.hidden;
    const tick = () => hidden() ? undefined : api.get("/requests/summary").then((r) => { if (alive) setS(r); setAppBadge((r.total ?? 0) + (r.announcements ?? 0)); }).catch(() => {});
    tick();
    const t = setInterval(tick, 30000);
    // لا طلبات والتطبيق في الخلفية؛ يُحدَّث العدّاد فور العودة إليه
    const web = typeof document !== "undefined" && !!document.addEventListener;
    if (web) document.addEventListener("visibilitychange", tick);
    return () => { alive = false; clearInterval(t); if (web) document.removeEventListener("visibilitychange", tick); };
  }, [enabled]);
  return s;
}
