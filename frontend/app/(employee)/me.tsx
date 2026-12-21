import { useState } from "react";
import { RefreshControl, ScrollView, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { useAuth } from "@/src/auth";
import { BrandCard } from "@/src/components/brand";
import { currentMonth, money, num } from "@/src/format";
import { useApi } from "@/src/hooks";
import { usesNativeTabs } from "@/src/navigation";
import { useTheme } from "@/src/theme";
import { SheetParams, SheetRow, typeBaseLabel, typeLabel, typeOf } from "@/src/types";
import { Card, EmptyState, ErrorView, Header, LineItem, Loading, MonthSwitcher, ProgressBar, S, SyncBadge, T } from "@/src/ui";

const pct = (v: number | null) => (v === null ? "—" : `${num(v * 100, 1)}%`);

export default function MyPerformance() {
  const { user } = useAuth();
  const { colors } = useTheme();
  const insets = useSafeAreaInsets();
  const [month, setMonth] = useState(currentMonth());
  const q = useApi<{ month: string; row: SheetRow; params: SheetParams; perms: Record<string, boolean> }>(user?.employee_id ? `/me/sheet?month=${month}` : null);
  const r = q.data?.row;
  const hist = useApi<{ months: { month: string; q: number | null; t: number | null; violations: number; losses: number | null }[] }>(user?.employee_id ? "/me/history?months=6" : null);

  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header title="أدائي" subtitle={user?.name} right={<SyncBadge />} />
      {!user?.employee_id ? (
        <EmptyState testID="not-linked-state" icon="link-outline" title="حسابك غير مرتبط بملف موظف" subtitle="اطلب من المسير إضافة بريدك الإلكتروني إلى ملفك ثم أعد الدخول" />
      ) : q.loading ? (
        <Loading />
      ) : q.error && !r ? (
        <ErrorView message={q.error} onRetry={q.refresh} />
      ) : r ? (
        <ScrollView contentContainerStyle={{ padding: S.lg, gap: S.lg, paddingBottom: (usesNativeTabs ? insets.bottom : 0) + S.xl }} refreshControl={<RefreshControl refreshing={q.refreshing} onRefresh={q.refresh} tintColor={colors.brandPrimary} />}>
          <MonthSwitcher month={month} onChange={setMonth} />
          <BrandCard testID="bonus-hero-card">
            <View style={{ padding: S.xl, gap: S.sm }}>
              <T variant="label" style={{ color: "#ffffff", opacity: 0.9 }}>{r.t === null ? "نتيجة الأداء" : "المنحة المستحقة"} — {typeLabel(q.data?.params.commission_types, r.perf_type)}</T>
              <T testID="final-bonus-value" variant="num" style={{ color: "#ffffff" }}>{r.t === null ? pct(r.q) : money(r.t)}</T>
              {r.t === null ? null : <T variant="body" style={{ color: "#ffffff", opacity: 0.9 }}>نتيجة الأداء: {pct(r.q)}</T>}
              <ProgressBar value={r.q ?? 0} onDark />
              <View style={{ alignSelf: "flex-end", backgroundColor: "rgba(255,255,255,0.16)", borderRadius: 999, paddingHorizontal: S.md, paddingVertical: 4 }}>
                <T variant="caption" style={{ color: "#ffffff" }}>{r.status === "✔" ? "✔ مستوفٍ للشروط" : r.status || "—"}</T>
              </View>
            </View>
          </BrandCard>
          <Card style={{ gap: 0 }}>
            <T variant="h2" style={{ paddingBottom: S.sm }}>تفاصيل الحساب</T>
            <LineItem label="الهندام والنظافة" value={r.hygiene === null ? "—" : `${num(r.hygiene * 100, 1)}% (معامل ${r.c === null ? "—" : num(r.c, 3)})`} />
            <LineItem label="الاحترام" value={r.respect ? `${r.respect} (معامل ${r.e === null ? "—" : num(r.e, 3)})` : "—"} />
            <LineItem label="الخسائر" value={r.losses === null ? "—" : `${money(r.losses)} (معامل ${r.g === null ? "—" : num(r.g, 3)})`} />
            <LineItem label="التأخرات والغيابات" value={r.days === null ? "—" : `${num(r.days)} يوم (معامل ${r.i === null ? "—" : num(r.i, 3)})`} />
            <LineItem label="مضاعف الأداء" value={pct(r.r)} />
            {r.base !== null ? <LineItem label={typeBaseLabel(typeOf(q.data?.params.commission_types, r.perf_type))} value={num(r.base)} /> : null}
            {r.t === null ? null : <LineItem label="المنحة القصوى" value={r.s === null ? "—" : money(r.s)} />}
            {r.t === null ? null : <LineItem label="المنحة المستحقة" value={money(r.t)} strong />}
            <LineItem label="مخالفات الشهر" value={String(r.violations)} tone={r.violations ? "error" : "muted"} />
          </Card>
          {hist.data?.months?.length ? (
            <Card style={{ gap: S.sm }} testID="history-card">
              <T variant="h2">آخر الأشهر</T>
              {hist.data.months.map((h) => (
                <View key={h.month} style={{ gap: 4 }}>
                  <LineItem label={h.month} value={`${pct(h.q)}${h.t === null ? "" : ` · ${money(h.t)}`}${h.violations ? ` · ${h.violations} مخالفة` : ""}`} />
                  <ProgressBar value={h.q ?? 0} />
                </View>
              ))}
            </Card>
          ) : null}
        </ScrollView>
      ) : null}
    </View>
  );
}


