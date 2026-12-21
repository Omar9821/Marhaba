import { useState } from "react";
import { RefreshControl, ScrollView, StyleSheet, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { useAuth } from "@/src/auth";
import { currentMonth, dayLabel, money, num } from "@/src/format";
import { useApi } from "@/src/hooks";
import { usesNativeTabs } from "@/src/navigation";
import { useTheme } from "@/src/theme";
import { MyViolations, ViolationEffect, ViolationEntry } from "@/src/types";
import { Card, EmptyState, ErrorView, Header, Icon, Loading, MonthSwitcher, Pill, ProgressBar, R, Row, S, T } from "@/src/ui";

const pct = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${num(v * 100, 1)}%`);
const dpct = (v: number | null) => (v === null ? "—" : `${v < 0 ? "−" : "+"}${num(Math.abs(v) * 100, 1)}%`);

/** تاريخ ووقت الإضافة، مثل: «الثلاثاء 3 فبراير · 14:32» */
function stamp(iso: string | null) {
  if (!iso) return "—";
  const d = new Date(iso);
  return `${dayLabel(iso.slice(0, 10))} · ${d.toLocaleTimeString("ar-DZ", { hour: "2-digit", minute: "2-digit" })}`;
}

export default function MyInfractions() {
  const { user } = useAuth();
  const { colors } = useTheme();
  const insets = useSafeAreaInsets();
  const [month, setMonth] = useState(currentMonth());
  const q = useApi<MyViolations>(user?.employee_id ? `/me/violations?month=${month}` : null);
  const v = q.data;

  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header title="سجل المخالفات" subtitle="كل مخالفة مسجَّلة عليك وأثرها على منحتك" />
      {!user?.employee_id ? (
        <EmptyState icon="link-outline" title="حسابك غير مرتبط بملف موظف" />
      ) : q.loading ? (
        <Loading />
      ) : q.error && !v ? (
        <ErrorView message={q.error} onRetry={q.refresh} />
      ) : v ? (
        <ScrollView contentContainerStyle={{ padding: S.lg, gap: S.lg, paddingBottom: (usesNativeTabs ? insets.bottom : 0) + S.xl }} refreshControl={<RefreshControl refreshing={q.refreshing} onRefresh={q.refresh} tintColor={colors.brandPrimary} />}>
          <MonthSwitcher month={month} onChange={setMonth} />
          <Summary v={v} />
          <ByType v={v} />
          {v.entries.length === 0 ? (
            <EmptyState icon="shield-checkmark-outline" title="سجل نظيف" subtitle="لا توجد مخالفات مسجلة في هذا الشهر، استمر!" testID="no-infractions-state" />
          ) : (
            v.entries.map((e, i) => <Entry key={e.id ?? i} e={e} amount={v.amount_visible} idx={i} />)
          )}
          {v.rules.length ? (
            <Card style={{ gap: S.sm }} testID="violation-rules">
              <T variant="h3">كيف تؤثر المخالفات على المنحة؟</T>
              {v.rules.map((r) => (
                <Row key={r.group} style={{ gap: S.sm, alignItems: "flex-start" }}>
                  <View style={{ width: 6, height: 6, borderRadius: 3, backgroundColor: colors.accent, marginTop: 9 }} />
                  <View style={{ flex: 1 }}>
                    <T variant="label">{r.label}</T>
                    <T variant="caption">{r.text}</T>
                  </View>
                </Row>
              ))}
            </Card>
          ) : null}
        </ScrollView>
      ) : null}
    </View>
  );
}

function Summary({ v }: { v: MyViolations }) {
  const { colors } = useTheme();
  const lostQ = v.now.q !== null && v.clean.q !== null ? v.now.q - v.clean.q : null;
  const lostT = v.now.t !== null && v.clean.t !== null ? v.now.t - v.clean.t : null;
  return (
    <Card style={{ gap: S.md }} testID="infractions-summary">
      <T variant="h2">ملخص الشهر</T>
      <Row style={{ gap: S.sm }}>
        <Box label="مخالفات" value={String(v.count)} tone={v.count ? "error" : undefined} />
        <Box label="تفتيشات" value={String(v.inspections)} />
      </Row>
      <View style={{ gap: 4 }}>
        <Row style={{ justifyContent: "space-between" }}>
          <T variant="caption">نتيجة الأداء الحالية</T>
          <T variant="label">{pct(v.now.q)}{lostQ ? <T variant="caption" color="error">{`  (${dpct(lostQ)} بسبب المخالفات)`}</T> : null}</T>
        </Row>
        <ProgressBar value={v.now.q ?? 0} />
      </View>
      <Row style={{ justifyContent: "space-between" }}>
        <T variant="caption">معامل المنحة</T>
        <T variant="label">{pct(v.now.r)}{v.clean.r !== null && v.now.r !== null && v.now.r < v.clean.r ? <T variant="caption" color="error">{`  بدل ${pct(v.clean.r)}`}</T> : null}</T>
      </Row>
      {v.amount_visible && v.now.t !== null ? (
        <Row style={{ justifyContent: "space-between" }}>
          <T variant="caption">المنحة المستحقة</T>
          <T variant="label">{money(v.now.t)}{lostT ? <T variant="caption" color="error">{`  (${money(lostT)})`}</T> : null}</T>
        </Row>
      ) : null}
      <View style={{ height: StyleSheet.hairlineWidth, backgroundColor: colors.divider }} />
      <T variant="caption">الأثر محسوب بترتيب أيام التفتيش: كل بطاقة أدناه تبيّن ما أضافته وحدها.</T>
    </Card>
  );
}

function Box({ label, value, tone }: { label: string; value: string; tone?: "error" }) {
  const { colors } = useTheme();
  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary, borderRadius: R.md, padding: S.md }}>
      <T variant="h3" numberOfLines={1} adjustsFontSizeToFit style={tone === "error" ? { color: colors.error } : undefined}>{value}</T>
      <T variant="caption">{label}</T>
    </View>
  );
}

function Entry({ e, amount, idx }: { e: ViolationEntry; amount: boolean; idx: number }) {
  const { colors } = useTheme();
  const n = e.items.reduce((a, i) => a + i.count, 0);
  return (
    <Card style={{ gap: S.sm, borderRightWidth: 4, borderRightColor: colors.accent }} testID={`infraction-item-${idx}`}>
      <Row style={{ justifyContent: "space-between", gap: S.sm }}>
        <View style={{ flex: 1 }}>
          <T variant="h3">{dayLabel(e.date)}</T>
          <T variant="caption">تاريخ المخالفة</T>
        </View>
        {n ? <Pill label={`${n} مخالفة`} tone="error" /> : null}
        {e.edited ? <Pill label="عُدّلت" tone="warning" /> : null}
      </Row>

      <Row style={{ flexWrap: "wrap", gap: S.xs }}>
        {e.items.map((i) => (
          <View key={i.code} style={{ backgroundColor: colors.errorSoft, borderRadius: R.pill, paddingHorizontal: S.md, paddingVertical: 4 }}>
            <T variant="caption" color="error">{i.label} × {i.count} · {i.impact_label}</T>
          </View>
        ))}
      </Row>
      {e.note ? <T style={{ backgroundColor: colors.surfaceSecondary, borderRadius: R.md, padding: S.md }}>{e.note}</T> : null}

      <Row style={{ gap: S.sm }}>
        <Icon name="time-outline" size={16} color={colors.muted} />
        <T variant="caption" style={{ flex: 1 }}>أُضيفت {stamp(e.added_at)}{e.added_by ? ` · بواسطة ${e.added_by}` : ""}{e.added_by_label ? ` (${e.added_by_label})` : ""}</T>
      </Row>
      {e.edited && e.updated_at ? (
        <Row style={{ gap: S.sm }}>
          <Icon name="create-outline" size={16} color={colors.muted} />
          <T variant="caption" style={{ flex: 1 }}>آخر تعديل {stamp(e.updated_at)}</T>
        </Row>
      ) : null}
      <Effect fx={e.effect} amount={amount} />
    </Card>
  );
}

function Effect({ fx, amount }: { fx: ViolationEffect; amount: boolean }) {
  const { colors } = useTheme();
  const none = !fx.q_delta && !fx.r_delta;
  return (
    <View style={{ backgroundColor: colors.brandTertiary, borderRadius: R.md, padding: S.md, gap: 6 }} testID="violation-effect">
      <T variant="label" style={{ color: colors.brand }}>أثرها على منحتك</T>
      {none ? (
        <T variant="caption">لا تغيّر نتيجتك وحدها (أثر هذا الباب محسوب سابقًا أو لا يؤثر).</T>
      ) : (
        <>
          <Row style={{ justifyContent: "space-between" }}>
            <T variant="caption">نتيجة الأداء</T>
            <T variant="label">{pct(fx.q_before)} ← {pct(fx.q_after)} <T variant="caption" color="error">{dpct(fx.q_delta)}</T></T>
          </Row>
          <Row style={{ justifyContent: "space-between" }}>
            <T variant="caption">معامل المنحة</T>
            <T variant="label">{pct(fx.r_before)} ← {pct(fx.r_after)} <T variant="caption" color="error">{dpct(fx.r_delta)}</T></T>
          </Row>
          {amount && fx.t_delta !== null ? (
            <Row style={{ justifyContent: "space-between" }}>
              <T variant="caption">المنحة</T>
              <T variant="label">{money(fx.t_after ?? 0)} <T variant="caption" color="error">{`(${fx.t_delta < 0 ? "−" : "+"}${money(Math.abs(fx.t_delta))})`}</T></T>
            </Row>
          ) : null}
        </>
      )}
    </View>
  );
}

/** كل أنواع المخالفات كما يراها المراقب، بعدد كل نوع في الشهر وأثره على المعامل لو سُجّل وحده. */
function ByType({ v }: { v: MyViolations }) {
  const { colors } = useTheme();
  return (
    <Card style={{ gap: S.sm }} testID="violations-by-type">
      <T variant="h3">المخالفات حسب النوع</T>
      {v.by_type.map((t, i) => (
        <View key={t.code} style={{ gap: 2, paddingVertical: S.xs, borderTopWidth: i ? StyleSheet.hairlineWidth : 0, borderTopColor: colors.divider }}>
          <Row style={{ justifyContent: "space-between", alignItems: "center", gap: S.sm }}>
            <View style={{ flex: 1 }}>
              <T variant="label">{t.label}</T>
              <T variant="caption">{t.impact_label}</T>
            </View>
            <Pill label={String(t.count)} tone={t.count ? "error" : "muted"} />
          </Row>
          {t.count ? (
            <T variant="caption">
              آخر إضافة: {stamp(t.last_added_at)}
              {t.solo_r_delta ? `  ·  أثره على المعامل: ${dpct(t.solo_r_delta)}` : "  ·  لا يغيّر المعامل وحده"}
            </T>
          ) : null}
        </View>
      ))}
    </Card>
  );
}
