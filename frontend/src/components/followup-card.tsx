import { useRouter } from "expo-router";
import { Pressable, View } from "react-native";

import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { Card, Pill, Row, S, T } from "@/src/ui";

type Followup = { month: string; until_day: number; rows: { employee_id: string; name: string; position: string; reasons: { key: string; text: string }[] }[] };

/** مؤشر المتابعة للمسيّر والمسؤول المباشر فقط: لا يظهر للعامل ولا يغيّر أي حساب. */
export function FollowupCard() {
  const { colors } = useTheme();
  const router = useRouter();
  const q = useApi<Followup>("/followup");
  if (!q.data) return null;
  const { rows, until_day } = q.data;
  return (
    <Card style={{ gap: S.sm }} testID="followup-card">
      <Row style={{ justifyContent: "space-between", gap: S.sm }}>
        <T variant="h3">يحتاج متابعة</T>
        <Pill label={rows.length ? `${rows.length} عامل` : "لا تنبيهات"} tone={rows.length ? "error" : "success"} />
      </Row>
      <T variant="caption">من 1 إلى {until_day} من الشهر، مع الفترة نفسها من الشهر السابق للمقارنة.</T>
      {rows.map((r) => (
        <Pressable key={r.employee_id} testID={`followup-${r.employee_id}`} onPress={() => router.push(`/employee/${r.employee_id}` as any)}>
          <View style={{ gap: 2, paddingTop: S.sm, borderTopWidth: 1, borderTopColor: colors.divider }}>
            <T variant="label">{r.name}{r.position ? ` · ${r.position}` : ""}</T>
            {r.reasons.map((w) => <T key={w.key} variant="caption" color="error">{w.text}</T>)}
          </View>
        </Pressable>
      ))}
    </Card>
  );
}
