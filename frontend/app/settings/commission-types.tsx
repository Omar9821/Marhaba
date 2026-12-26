import { useRouter } from "expo-router";
import { useEffect, useState } from "react";
import { Pressable, View } from "react-native";
import { KeyboardAwareScrollView } from "react-native-keyboard-controller";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { api, uid } from "@/src/api";
import { useAuth } from "@/src/auth";
import { parseNum } from "@/src/components/sheet-ui";
import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { SheetParams } from "@/src/types";
import { Btn, Card, Chip, Field, Header, Icon, Loading, Row, S, SwitchRow, T, useToast } from "@/src/ui";

type Form = { id: string; label: string; kind: "rate" | "pool"; base_label: string; unit: string; rate: string; share: string; threshold: string; rate2: string; tier_cap: string; daily: boolean };
const isMoney = (u: string) => !u.trim() || u.trim() === "دج";

const toForm = (t: SheetParams["commission_types"][number]): Form => ({
  id: t.id, label: t.label, kind: t.kind, base_label: t.base_label, unit: t.unit,
  rate: String(Math.round((isMoney(t.unit) ? t.rate * 100 : t.rate) * 1e6) / 1e6), share: String(Math.round(t.share * 100 * 1e6) / 1e6),
  daily: !!t.daily, threshold: String(t.threshold ?? 0), tier_cap: String(t.tier_cap ?? 0),
  rate2: String(Math.round((isMoney(t.unit) ? (t.rate2 ?? 0) * 100 : (t.rate2 ?? 0)) * 1e6) / 1e6),
});

const mk = (id: string, label: string, base_label: string, unit: string, rate: string, threshold: string, share = "40"): Form =>
  ({ id, label, kind: "rate", base_label, unit, rate, share, threshold, rate2: "0", tier_cap: "0", daily: false });
const POOL: Form = { id: "pool", label: "عامل (مجمَّع)", kind: "pool", base_label: "", unit: "", rate: "0", share: "0", threshold: "0", rate2: "0", tier_cap: "0", daily: false };
// قوالب جاهزة تملأ النموذج فقط (لا تُحفظ إلا بالضغط على «حفظ») ويمكن تعديل كل رقم فيها
const PRESETS: { label: string; for: string[]; items: Form[] }[] = [
  { label: "جملة: عون تجاري", for: ["commercial", "other"], items: [mk("agent", "عون تجاري", "المبالغ المحصَّلة (دون عروض الجذب)", "دج", "0.3", "6000000"), POOL] },
  { label: "تجزئة: عون تجاري", for: ["commercial", "other"], items: [mk("agent", "عون تجاري", "المبالغ المحصَّلة", "دج", "0.3", "2000000"), POOL] },
  { label: "تركيب: قطع يومية فوق العتبة", for: ["mirrors", "other"], items: [{ ...mk("piece", "تركيب", "عدد القطع المنتجة والمركّبة", "قطعة", "20", "10"), daily: true }, POOL] },
];

export default function CommissionTypesScreen() {
  const { colors } = useTheme();
  const insets = useSafeAreaInsets();
  const router = useRouter();
  const toast = useToast();
  const q = useApi<SheetParams>("/sheet/params");
  const [items, setItems] = useState<Form[]>([]);
  const { user } = useAuth();
  const presets = PRESETS.filter((p) => p.for.includes(user?.branch?.activity ?? "other"));   // قوالب نشاط هذا الفرع فقط
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (q.data) setItems(q.data.commission_types.map(toForm));
  }, [q.data]);
  const upd = (i: number, k: keyof Form, v: any) => setItems((s) => s.map((x, j) => (j === i ? { ...x, [k]: v } : x)));

  const save = async () => {
    const out = [];
    for (const it of items) {
      if (!it.label.trim()) return toast("أدخل اسم كل نوع", "error");
      const rate = parseNum(it.rate) ?? 0;
      const share = parseNum(it.share) ?? 0;
      if (it.kind === "rate" && rate < 0) return toast(`قيمة غير صالحة في «${it.label}»`, "error");
      if (share < 0 || share > 100) return toast(`الحصة المشروطة في «${it.label}» بين 0 و100%`, "error");
      const thr = parseNum(it.threshold) ?? 0, cap = parseNum(it.tier_cap) ?? 0, r2 = parseNum(it.rate2) ?? 0;
      if (thr < 0 || cap < 0 || r2 < 0) return toast(`قيمة غير صالحة في «${it.label}»`, "error");
      out.push({ daily: it.kind === "rate" && it.daily, threshold: it.kind === "pool" ? 0 : thr, tier_cap: it.kind === "pool" ? 0 : cap,
        rate2: it.kind === "pool" ? 0 : isMoney(it.unit) ? r2 / 100 : r2, id: it.id, label: it.label.trim(), kind: it.kind, base_label: it.base_label.trim(), unit: it.unit.trim(),
        rate: it.kind === "pool" ? 0 : isMoney(it.unit) ? rate / 100 : rate, share: it.kind === "pool" ? 0 : share / 100 });
    }
    setSaving(true);
    try {
      await api.put("/sheet/params", { ...q.data, commission_types: out });
      toast("تم حفظ أنواع العمولة");
      router.back();
    } catch (e: any) {
      toast(e?.message || "تعذر الحفظ", "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header back title="أنواع العمولة" subtitle={user?.branch?.name ? `خاصة بفرع ${user.branch.name}` : "خاصة بهذا الفرع"} />
      {q.loading ? <Loading /> : (
        <>
          <KeyboardAwareScrollView bottomOffset={90} keyboardShouldPersistTaps="handled" contentContainerStyle={{ padding: S.lg, gap: S.lg, paddingBottom: S.xl }}>
            <T variant="caption">«عمولة على أساس» (رقم أعمال، مبالغ محصَّلة، قطع مركّبة، أو أي أساس): المنحة القصوى = (الأساس الذي يكتبه المسير − العتبة) × النسبة أو سعر الوحدة، مع شريحة ثانية اختيارية، والحصة المشروطة بالأداء تتأثر بنتيجة التفتيش. «مجمَّع»: لا أساس له، يُوزَّع عليه المجمَّع حسب وزن المنصب.</T>
            {presets.length ? <Card style={{ gap: S.sm }}>
              <T variant="label" color="muted">قوالب جاهزة (تملأ الحقول لتعدّلها ثم تحفظ)</T>
              <Row style={{ gap: S.sm, flexWrap: "wrap" }}>
                {presets.map((p) => <Chip key={p.label} label={p.label} selected={false} onPress={() => setItems(p.items.map((x) => ({ ...x })))} />)}
              </Row>
            </Card> : null}
            {items.map((it, i) => {
              const money = isMoney(it.unit);
              return (
                <Card key={it.id} style={{ gap: S.md }} testID={`ctype-${i}`}>
                  <Row style={{ justifyContent: "space-between" }}>
                    <T variant="label" color="muted">النوع {i + 1}</T>
                    {it.id !== "pool" ? (
                      <Pressable testID={`ctype-remove-${i}`} onPress={() => setItems((s) => s.filter((_, j) => j !== i))} style={{ width: 44, height: 44, alignItems: "center", justifyContent: "center" }}>
                        <Icon name="trash-outline" size={20} color={colors.error} />
                      </Pressable>
                    ) : null}
                  </Row>
                  <Field testID={`ctype-label-${i}`} label="اسم النوع" value={it.label} onChangeText={(v) => upd(i, "label", v)} placeholder="مثال: متر مربع" />
                  <Row style={{ gap: S.sm }}>
                    <Chip label="عمولة على أساس" selected={it.kind === "rate"} onPress={() => upd(i, "kind", "rate")} />
                    <Chip label="مجمَّع (حسب الوزن)" selected={it.kind === "pool"} onPress={() => upd(i, "kind", "pool")} />
                  </Row>
                  {it.kind === "rate" ? (
                    <>
                      <Field testID={`ctype-base-${i}`} label="اسم الأساس" value={it.base_label} onChangeText={(v) => upd(i, "base_label", v)} placeholder="رقم الأعمال / المتر المربع / المبالغ المستردة" />
                      <Field testID={`ctype-unit-${i}`} label="وحدة الأساس" value={it.unit} onChangeText={(v) => upd(i, "unit", v)} placeholder="دج أو متر أو م²…" hint="«دج» ← النسبة بالمئة من المبلغ · أي وحدة أخرى ← سعر الوحدة بالدينار" />
                      <Field testID={`ctype-rate-${i}`} label={money ? "نسبة العمولة (%)" : `سعر الوحدة (دج لكل ${it.unit.trim()})`} value={it.rate} onChangeText={(v) => upd(i, "rate", v)} keyboardType="decimal-pad" />
                      <SwitchRow testID={`ctype-daily-${i}`} label="إنتاج يومي (يُسجَّل كل يوم)" value={it.daily} onChange={(v) => upd(i, "daily", v)}
                        hint="تُكتب الكمية المنتجة يومياً في شاشة المخالفات؛ يُقارَن كل يوم بالعتبة، ويُجمع الفارق فوقها في الشهر ويُحسب عليه المبلغ" />
                      <Field testID={`ctype-threshold-${i}`} label={it.daily ? `العتبة اليومية (${it.unit.trim() || "قطعة"} في اليوم)` : `العتبة لكل عون (${it.unit.trim() || "دج"})`} value={it.threshold} onChangeText={(v) => upd(i, "threshold", v)} keyboardType="decimal-pad" hint="تُحسب العمولة على ما يتجاوز هذه العتبة فقط. اتركها 0 لتُحسب على كامل الأساس" />
                      <Field testID={`ctype-cap-${i}`} label="سقف الشريحة الأولى فوق العتبة (اختياري)" value={it.tier_cap} onChangeText={(v) => upd(i, "tier_cap", v)} keyboardType="decimal-pad" hint="اتركه 0 إن لم توجد شريحة ثانية" />
                      {parseNum(it.tier_cap) ? <Field testID={`ctype-rate2-${i}`} label={money ? "نسبة الشريحة الثانية (%)" : "سعر وحدة الشريحة الثانية (دج)"} value={it.rate2} onChangeText={(v) => upd(i, "rate2", v)} keyboardType="decimal-pad" hint="تُطبَّق على ما زاد عن سقف الشريحة الأولى" /> : null}
                      <Field testID={`ctype-share-${i}`} label="الحصة المشروطة بالأداء (%)" value={it.share} onChangeText={(v) => upd(i, "share", v)} keyboardType="decimal-pad" hint="النسبة من العمولة التي تتأثر بنتيجة الأداء" />
                    </>
                  ) : <T variant="caption">يُوزَّع عليهم المجمَّع بنسبة وزن المنصب المكتوب في ملف الموظف.</T>}
                </Card>
              );
            })}
            <Btn testID="ctype-add" title="إضافة نوع عمولة" variant="secondary" icon="add"
              onPress={() => setItems((s) => [...s, { id: "t" + uid().slice(-8), label: "", kind: "rate", base_label: "", unit: "دج", rate: "0", share: "40", threshold: "0", rate2: "0", tier_cap: "0", daily: false }])} />
          </KeyboardAwareScrollView>
          <View style={{ padding: S.lg, paddingBottom: insets.bottom + S.md, backgroundColor: colors.surface, borderTopWidth: 1, borderTopColor: colors.border }}>
            <Btn testID="ctype-save" title="حفظ" onPress={save} loading={saving} />
          </View>
        </>
      )}
    </View>
  );
}
