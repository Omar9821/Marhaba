import { useRouter } from "expo-router";
import { useEffect, useState } from "react";
import { Pressable, View } from "react-native";
import { KeyboardAwareScrollView } from "react-native-keyboard-controller";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { api, uid } from "@/src/api";
import { num } from "@/src/format";
import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { parseNum } from "@/src/components/sheet-ui";
import { SheetParams, ViolationType } from "@/src/types";
import { Btn, Card, Field, Header, Icon, Loading, Row, S, SwitchRow, T, useToast } from "@/src/ui";

export default function ViolationTypesScreen() {
  const { colors } = useTheme();
  const insets = useSafeAreaInsets();
  const router = useRouter();
  const toast = useToast();
  const q = useApi<SheetParams>("/sheet/params");
  type Item = Omit<ViolationType, "weight" | "limit"> & { weight: string; limit: string };
  const [items, setItems] = useState<Item[]>([]);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (q.data) setItems(q.data.violation_types.map((t) => ({ ...t, weight: String(Math.round((t.weight ?? 0) * 100 * 1e4) / 1e4), limit: String(t.limit ?? 3) })));
  }, [q.data]);
  const upd = (i: number, patch: Partial<Item>) => setItems((s) => s.map((x, j) => (j === i ? { ...x, ...patch } : x)));

  const total = items.reduce((a, t) => a + (t.active ? (parseNum(t.weight) ?? 0) / 100 : 0), 0) + (q.data?.w_loss ?? 0);
  const shareText = (t: Item) => {
    const w = (parseNum(t.weight) ?? 0) / 100, l = parseNum(t.limit) ?? 0;
    if (!w) return "لا يؤثر على المنحة";
    const share = total > 0 && t.active ? (w / total) * 100 : 0;
    return `حصتها من نتيجة الأداء ${num(share, 1)}% · كل مخالفة تُنقص ${l > 0 ? num(share / l, 1) : num(share, 1)}% من النتيجة`;
  };

  const save = async () => {
    if (items.some((t) => !t.label.trim())) return toast("أدخل اسم كل مخالفة", "error");
    for (const t of items) {
      const w = parseNum(t.weight), l = parseNum(t.limit);
      if (w === null || w < 0 || w > 100) return toast(`وزن «${t.label}» بين 0 و100%`, "error");
      if (w > 0 && (l === null || l < 0)) return toast(`حدّ «${t.label}» غير صالح`, "error");
    }
    setSaving(true);
    try {
      await api.put("/sheet/params", { ...q.data, violation_types: items.map((t) => ({ ...t, label: t.label.trim(), weight: (parseNum(t.weight) ?? 0) / 100, limit: parseNum(t.limit) ?? 3 })) });
      toast("تم حفظ أنواع المخالفات");
      router.back();
    } catch (e: any) {
      toast(e?.message || "تعذر الحفظ", "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header back title="أنواع المخالفات" subtitle="لكل مخالفة وزنها وحدّها المستقلان" />
      {q.loading ? <Loading /> : (
        <>
          <KeyboardAwareScrollView bottomOffset={90} keyboardShouldPersistTaps="handled" contentContainerStyle={{ padding: S.lg, gap: S.lg, paddingBottom: S.xl }}>
            <T variant="caption">لكل مخالفة وزنها وحدّها: كل مخالفة تُنقص (1 ÷ الحد) من وزنها، وتسقط كاملة عند بلوغ الحد (الحد 1 = أول مخالفة تُسقطها). الأوزان نسبية: حصة المخالفة من نتيجة الأداء = وزنها ÷ مجموع الأوزان (مع وزن الخسائر). وزن 0 = «لا يؤثر» (للتوثيق فقط). المخالفة المعطَّلة تختفي من الإدخال وتبقى سجلاتها السابقة.</T>
            <Card style={{ gap: S.xs }} testID="vtype-total">
              <T variant="label">مجموع الأوزان (مع الخسائر {q.data ? `${num(q.data.w_loss * 100, 1)}%` : ""}): {num(total * 100, 1)}%</T>
            </Card>
            {items.map((t, i) => (
              <Card key={t.code} style={{ gap: S.md, opacity: t.active ? 1 : 0.6 }} testID={`vtype-${i}`}>
                <Field testID={`vtype-label-${i}`} label="اسم المخالفة" value={t.label} onChangeText={(v) => upd(i, { label: v })} />
                <Row style={{ gap: S.sm }}>
                  <View style={{ flex: 1 }}><Field testID={`vtype-weight-${i}`} label="الوزن (%)" value={t.weight} onChangeText={(v) => upd(i, { weight: v })} keyboardType="decimal-pad" /></View>
                  <View style={{ flex: 1 }}><Field testID={`vtype-limit-${i}`} label="تسقط عند (مخالفات)" value={t.limit} onChangeText={(v) => upd(i, { limit: v })} keyboardType="decimal-pad" /></View>
                </Row>
                <T variant="caption">{shareText(t)}</T>
                <SwitchRow label="مفعَّلة" value={t.active} onChange={(v) => upd(i, { active: v })} />
              </Card>
            ))}
            <Btn testID="vtype-add" title="إضافة مخالفة" variant="secondary" icon="add"
              onPress={() => setItems((s) => [...s, { code: "v" + uid().slice(-8), label: "", impact: "none", active: true, weight: "2", limit: "3" }])} />
          </KeyboardAwareScrollView>
          <View style={{ padding: S.lg, paddingBottom: insets.bottom + S.md, backgroundColor: colors.surface, borderTopWidth: 1, borderTopColor: colors.border }}>
            <Btn testID="vtype-save" title="حفظ" onPress={save} loading={saving} />
          </View>
        </>
      )}
    </View>
  );
}
