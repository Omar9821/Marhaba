import { useState } from "react";
import { View } from "react-native";

import { dayLabel, money, num } from "@/src/format";
import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { HubWeekly } from "@/src/types";
import { Card, ErrorView, Loading, Pill, Row, S, Segmented, T } from "@/src/ui";

/** ملخص الأسبوع (السبت ← الجمعة) لكل الفروع: الأداء والمخالفات والطلبات المعلقة. */
export function WeeklyCard() {
  const { colors } = useTheme();
  const [ago, setAgo] = useState<"0" | "1">("1");
  const q = useApi<HubWeekly>(`/hub/weekly?weeks_ago=${ago}`);
  const d = q.data;
  const diff = (n: number, p: number) => (n === p ? "كالأسبوع السابق" : n > p ? `▲ ${n - p} عن الأسبوع السابق` : `▼ ${p - n} عن الأسبوع السابق`);
  return (
    <Card style={{ gap: S.sm }} testID="hub-weekly">
      <T variant="h3">ملخص الأسبوع</T>
      <Segmented testID="weekly-seg" value={ago} onChange={setAgo} options={[{ key: "1", label: "الأسبوع المنتهي" }, { key: "0", label: "الأسبوع الجاري" }]} />
      {q.loading ? <Loading /> : q.error && !d ? <ErrorView message={q.error} onRetry={q.refresh} /> : d ? (
        <>
          <T variant="caption">{dayLabel(d.from)} ← {dayLabel(d.to)} · الطلبات المعلقة حسب وضعها الآن</T>
          {d.branches.map((b) => (
            <View key={b.id} testID={`weekly-${b.id}`} style={{ gap: S.xs, paddingTop: S.sm, borderTopWidth: 1, borderTopColor: colors.divider }}>
              <Row style={{ justifyContent: "space-between", gap: S.sm }}>
                <T variant="label" style={{ flex: 1 }}>{b.name}</T>
                <T variant="caption">متوسط أداء الشهر: {b.avg_q === null ? "—" : `${num(b.avg_q * 100, 1)}%`}</T>
              </Row>
              <T variant="caption">المخالفات: {b.violations} ({diff(b.violations, b.violations_prev)}){b.top_violation ? ` · الأكثر: ${b.top_violation.label} × ${b.top_violation.count}` : ""}</T>
              <T variant="caption">أيام التفتيش: {b.inspections} · الخسائر: {money(b.losses)} · طلبات جديدة: {b.requests_new}</T>
              <Row style={{ gap: S.xs, flexWrap: "wrap" }}>
                <Pill label={b.pending ? `طلبات معلقة: ${b.pending}` : "لا طلبات معلقة"} tone={b.pending ? "warning" : "success"} />
                {b.late ? <Pill label={`دون رد أكثر من 24 ساعة: ${b.late}`} tone="error" /> : null}
                {b.inquiries_overdue ? <Pill label={`استفسارات تجاوزت المهلة: ${b.inquiries_overdue}`} tone="error" /> : null}
              </Row>
            </View>
          ))}
        </>
      ) : null}
    </Card>
  );
}
