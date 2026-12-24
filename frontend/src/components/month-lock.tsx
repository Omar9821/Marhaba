import { useState } from "react";
import { View } from "react-native";

import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { Btn, ConfirmSheet, Icon, Row, S, T, useToast } from "@/src/ui";

type St = { month: string; closed: boolean; status: "open" | "closed" | "reopened"; closed_at?: string | null; reopened_by?: string | null };

/** شريط حالة الشهر: الأشهر المنتهية تُغلق تلقائيًا ولا يفتحها ولا يعدّلها إلا المسيّر. */
export function MonthLock({ month, onChange }: { month: string; onChange?: () => void }) {
  const { colors } = useTheme();
  const { user } = useAuth();
  const toast = useToast();
  const q = useApi<St>(`/months/${month}/status`);
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const st = q.data;
  if (!st || st.status === "open") return null;
  const isAdmin = user?.role === "admin";
  const closed = st.status === "closed";

  const act = async () => {
    setBusy(true);
    try {
      await api.post(`/months/${month}/${closed ? "reopen" : "close"}`, {});
      toast(closed ? "فُتح الشهر للتعديل" : "أُغلق الشهر");
      setAsk(false);
      await q.reload();
      onChange?.();
    } catch (e: any) {
      toast(e?.message || "تعذر التنفيذ", "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <View testID="month-lock" style={{ gap: S.sm, padding: S.md, borderRadius: 14, backgroundColor: closed ? colors.surfaceTertiary : colors.warningSoft }}>
      <Row style={{ gap: S.sm }}>
        <Icon name={closed ? "lock-closed-outline" : "lock-open-outline"} size={18} color={closed ? colors.onSurface : colors.warning} />
        <T variant="label" style={{ flex: 1 }}>{closed ? "الشهر مغلق — نتائجه ثابتة ولا يعدّله إلا المسيّر" : `الشهر مفتوح للتعديل (فتحه ${st.reopened_by || "المسيّر"})`}</T>
      </Row>
      {isAdmin ? (
        <Btn testID="month-lock-button" title={closed ? "فتح الشهر للتعديل" : "إغلاق الشهر من جديد"} variant={closed ? "outline" : "primary"} onPress={() => setAsk(true)} />
      ) : null}
      <ConfirmSheet visible={ask} title={closed ? "فتح الشهر للتعديل" : "إغلاق الشهر"} loading={busy} confirmLabel={closed ? "فتح الشهر" : "إغلاق الشهر"}
        message={closed ? "سيُفتح هذا الشهر للتعديل (مخالفات، إنتاج، أرقام الأعمال) حتى تغلقه من جديد. يُسجَّل اسمك." : "ستُثبَّت نتائج هذا الشهر بالمعاملات الحالية ويُمنع التعديل إلا بفتحه من جديد."}
        onConfirm={act} onClose={() => setAsk(false)} />
    </View>
  );
}
