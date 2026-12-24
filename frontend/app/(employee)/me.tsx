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
              <View style={{ flexDirection: "row-reverse", gap: S.lg, flexWrap: "wrap" }}>
                <T testID="perf-rate" variant="body" style={{ color: "#ffffff", opacity: 0.95 }}>معدل الأداء: {pct(r.q)}</T>
                {r.t === null ? null : <T testID="bonus-rate" variant="body" style={{ color: "#ffffff", opacity: 0.95 }}>معدل المنحة: {pct(r.r)}</T>}
              </View>
              <ProgressBar value={r.q ?? 0} onDark />
              <View style={{ alignSelf: "flex-end", backgroundColor: "rgba(255,255,255,0.16)", borderRadius: 999, paddingHorizontal: S.md, paddingVertical: 4 }}>
                <T variant="caption" style={{ color: "#ffffff" }}>{r.status === "✔" ? "✔ مستوفٍ للشروط" : r.status || "—"}</T>
              </View>
            </View>
          </BrandCard>
          <Card style={{ gap: 0 }}>
            <T variant="h2" style={{ paddingBottom: S.sm }}>تفاصيل الحساب</T>
            {(r.items ?? []).map((it) => (
              <LineItem key={it.code} label={it.label}
                value={`${it.count} مخالفة · يبقى ${pct(it.score)} من وزنها (${num(it.weight * 100, 1)}%)`} tone={it.count ? "error" : "muted"} />
            ))}
            <LineItem label="الخسائر" value={r.losses === null ? "—" : `${money(r.losses)} (معامل ${r.g === null ? "—" : num(r.g, 3)})`} />
            <LineItem label="معدل الأداء" value={pct(r.q)} strong />
            <LineItem label="معدل المنحة" value={pct(r.r)} strong />
            {r.base !== null && (typeOf(q.data?.params.commission_types, r.perf_type)?.share ?? 0) > 0 ? (
              <T variant="caption" style={{ paddingVertical: S.sm }}>
                {`جزء ${num((typeOf(q.data?.params.commission_types, r.perf_type)?.share ?? 0) * 100, 0)}% فقط من المنحة يتأثر بمعدل الأداء، لذلك يكون معدل المنحة أعلى منه.`}
              </T>
            ) : null}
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


