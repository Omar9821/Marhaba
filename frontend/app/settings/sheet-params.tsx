import { useRouter } from "expo-router";
import { useEffect, useState } from "react";
import { View } from "react-native";
import { KeyboardAwareScrollView } from "react-native-keyboard-controller";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { parseNum } from "@/src/components/sheet-ui";
import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { SheetParams } from "@/src/types";
import { Btn, Card, Field, Header, Loading, S, T, useToast } from "@/src/ui";

type NumKey = Exclude<keyof SheetParams, "commission_types" | "violation_types">;
type Def = { key: NumKey; label: string; unit: string; scale: number; hint?: string };
const GROUPS: { title: string; defs: Def[] }[] = [
  { title: "الخسائر", defs: [
    { key: "loss_limit", label: "حدّ الخسائر", unit: "دج", scale: 1, hint: "يتناقص المعامل خطياً حتى يبلغ الصفر عند هذا الحد" },
    { key: "w_loss", label: "وزن الخسائر", unit: "%", scale: 100 },
  ] },
  { title: "المجمَّع والصندوق الترفيهي", defs: [
    { key: "pool_threshold", label: "عتبة رقم أعمال الفرع للمجمَّع", unit: "دج", scale: 1, hint: "يُحسب المجمَّع على ما يتجاوز هذه العتبة فقط (0 = على كامل رقم الأعمال)" },
    { key: "pool_rate", label: "نسبة المجمَّع الموزَّع على العمال", unit: "% من رقم الأعمال", scale: 100 },
    { key: "fund_ratio", label: "نسبة الفرق للصندوق الترفيهي", unit: "%", scale: 100 },
  ] },
];

export default function SheetParamsScreen() {
  const { colors } = useTheme();
  const insets = useSafeAreaInsets();
  const router = useRouter();
  const toast = useToast();
  const q = useApi<SheetParams>("/sheet/params");
  const [f, setF] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const { user } = useAuth();
  const bp = useApi<{ gross_margin: number }>(user?.is_owner ? "/bonus/params" : null);   // هامش ربح الفرع (للمسؤول العام)
  const fu = useApi<{ settings: Record<string, number> }>("/followup");
  const [fs, setFs] = useState<Record<string, string>>({});
  useEffect(() => { if (fu.data) setFs(Object.fromEntries(Object.entries(fu.data.settings).map(([k, v]) => [k, String(v)]))); }, [fu.data]);
  const [margin, setMargin] = useState("");
  useEffect(() => { if (bp.data) setMargin(String(Math.round(bp.data.gross_margin * 1e4) / 100)); }, [bp.data]);

  useEffect(() => {
    if (!q.data) return;
    const m: Record<string, string> = {};
    GROUPS.forEach((g) => g.defs.forEach((d) => { m[d.key] = String(Math.round(q.data![d.key] * d.scale * 1e6) / 1e6); }));
    setF(m);
  }, [q.data]);

  const save = async () => {
    const body: Record<string, number> = {};
    for (const g of GROUPS) for (const d of g.defs) {
      const v = parseNum(f[d.key] ?? "");
      if (v === null || v < 0) return toast(`قيمة غير صالحة: ${d.label}`, "error");
      body[d.key] = v / d.scale;
    }
    if (body.pass_threshold > 1 || body.pool_rate > 1 || body.fund_ratio > 1)
      return toast("النسب يجب ألا تتجاوز 100%", "error");
    const mg = parseNum(margin);
    if (bp.data && (mg === null || mg < 0 || mg > 100)) return toast("هامش الربح بين 0 و100%", "error");
    setSaving(true);
    try {
      if (fu.data) await api.put("/followup/settings", { min_perf: parseNum(fs.min_perf ?? ""), absences: parseNum(fs.absences ?? ""), lates: parseNum(fs.lates ?? "") });
      if (bp.data) await api.put("/bonus/params", { params: { gross_margin: (mg ?? 0) / 100 } });
      await api.put("/sheet/params", { ...q.data, ...body });
      toast("تم حفظ المعاملات");
      router.back();
    } catch (e: any) {
      toast(e?.message || "تعذر الحفظ", "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header back title="معاملات جدول الأداء" subtitle="الأوزان والحدود والمجمَّع والصندوق" />
      {q.loading ? <Loading /> : (
        <>
          <KeyboardAwareScrollView bottomOffset={90} keyboardShouldPersistTaps="handled" contentContainerStyle={{ padding: S.lg, gap: S.lg, paddingBottom: S.xl }}>
            <T variant="caption">أوزان المخالفات وحدودها (الهندام والاحترام والتأخرات وغيرها) تُضبط لكل مخالفة على حدة من «أنواع المخالفات». هنا الخسائر والمجمَّع والصندوق فقط.</T>
            {GROUPS.map((g) => (
              <Card key={g.title} style={{ gap: S.md }}>
                <T variant="h3">{g.title}</T>
                {g.defs.map((d) => (
                  <Field key={d.key} testID={`param-${d.key}`} label={`${d.label} (${d.unit})`} hint={d.hint} value={f[d.key] ?? ""}
                    onChangeText={(v) => setF((s) => ({ ...s, [d.key]: v }))} keyboardType="decimal-pad" />
                ))}
              </Card>
            ))}
            {fu.data ? (
              <Card style={{ gap: S.md }}>
                <T variant="h3">تنبيه «يحتاج متابعة»</T>
                <T variant="caption">يظهر للمسيّر والمسؤول المباشر فقط، ولا يغيّر أي حساب.</T>
                <Field testID="fu-drop" label="الأداء أقل من (%)" value={fs.min_perf ?? ""} onChangeText={(v) => setFs((s) => ({ ...s, min_perf: v }))} keyboardType="decimal-pad" />
                <Field testID="fu-abs" label="عدد الغيابات غير المبررة في الشهر" value={fs.absences ?? ""} onChangeText={(v) => setFs((s) => ({ ...s, absences: v }))} keyboardType="number-pad" />
                <Field testID="fu-late" label="عدد التأخرات في الشهر" value={fs.lates ?? ""} onChangeText={(v) => setFs((s) => ({ ...s, lates: v }))} keyboardType="number-pad" />
              </Card>
            ) : null}
            {bp.data ? (
              <Card style={{ gap: S.md }}>
                <T variant="h3">هامش ربح هذا الفرع</T>
                <Field testID="param-gross-margin" label="هامش الربح الإجمالي (%)" value={margin} onChangeText={setMargin} keyboardType="decimal-pad"
                  hint="لمؤشرات الربح في البوابة العامة فقط، ولا يغيّر أي منحة. يظهر للمسؤول العام وحده" />
              </Card>
            ) : null}
          </KeyboardAwareScrollView>
          <View style={{ padding: S.lg, paddingBottom: insets.bottom + S.md, backgroundColor: colors.surface, borderTopWidth: 1, borderTopColor: colors.border }}>
            <Btn testID="save-params-button" title="حفظ المعاملات" onPress={save} loading={saving} />
          </View>
        </>
      )}
    </View>
  );
}
