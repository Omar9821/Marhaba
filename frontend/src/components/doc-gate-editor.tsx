import { useState } from "react";
import { Pressable, View } from "react-native";

import { api } from "@/src/api";
import { useTheme } from "@/src/theme";
import { QuizQuestion, StaffDocument } from "@/src/types";
import { Btn, Chip, Field, Icon, Row, S, SwitchRow, T, useToast } from "@/src/ui";

const BLANK: QuizQuestion = { q: "", options: ["", "", ""], correct: 0, hint: "" };

/** المسيّر: جعل الوثيقة إلزامية قبل دخول اللوحة، وأسئلتها. */
export function DocGateEditor({ doc, onClose, onSaved }: { doc: StaffDocument; onClose: () => void; onSaved: () => void }) {
  const { colors } = useTheme();
  const toast = useToast();
  const [on, setOn] = useState(doc.mandatory);
  const [ask, setAsk] = useState(doc.ask);
  const [qs, setQs] = useState<QuizQuestion[]>(doc.quiz);
  const [busy, setBusy] = useState(false);
  const edit = (i: number, x: Partial<QuizQuestion>) => setQs((l) => l.map((q, k) => (k === i ? { ...q, ...x } : q)));
  const save = async () => {
    setBusy(true);
    try { await api.put(`/documents/${doc.id}/gate`, { mandatory: on, ask, quiz: qs }); toast("تم الحفظ"); onSaved(); }
    catch (e: any) { toast(e?.message || "تعذر الحفظ", "error"); } finally { setBusy(false); }
  };
  return (
    <View style={{ gap: S.md, borderTopWidth: 1, borderTopColor: colors.border, paddingTop: S.md }} testID="gate-editor">
      <SwitchRow testID="gate-on" label="إلزامية قبل دخول اللوحة" value={on} onChange={setOn} hint="لا يدخل العامل لوحته قبل الاطلاع والإجابة الصحيحة" />
      <T variant="label">عدد الأسئلة لكل عامل</T>
      <Row style={{ gap: S.sm, flexWrap: "wrap" }}>{[0, 1, 2, 3, 4, 5].map((n) => <Chip key={n} testID={`gate-ask-${n}`} label={n ? String(n) : "بلا أسئلة"} selected={ask === n} onPress={() => setAsk(n)} />)}</Row>
      {ask > 0 && qs.length < ask ? <T variant="caption" color="warning">أضفت {qs.length} من الأسئلة، والمطلوب {ask} على الأقل.</T> : null}
      {qs.map((x, i) => (
        <View key={x.id ?? i} style={{ gap: S.sm, backgroundColor: colors.surfaceSecondary, borderRadius: 12, padding: S.md }}>
          <Row style={{ justifyContent: "space-between", alignItems: "center" }}>
            <T variant="label">السؤال {i + 1}</T>
            <Btn testID={`gate-del-${i}`} small variant="ghost" icon="trash-outline" title="حذف" onPress={() => setQs((l) => l.filter((_, k) => k !== i))} />
          </Row>
          <Field label="نص السؤال" value={x.q} onChangeText={(v) => edit(i, { q: v })} multiline />
          <T variant="caption">اضغط الدائرة أمام الجواب الصحيح</T>
          {x.options.map((o, k) => (
            <Row key={k} style={{ gap: S.sm, alignItems: "center" }}>
              <Pressable testID={`gate-correct-${i}-${k}`} accessibilityRole="radio" accessibilityState={{ checked: x.correct === k }} onPress={() => edit(i, { correct: k })} style={{ width: 44, height: 44, alignItems: "center", justifyContent: "center" }}>
                <Icon name={x.correct === k ? "checkmark-circle" : "ellipse-outline"} size={24} color={x.correct === k ? colors.success : colors.muted} />
              </Pressable>
              <View style={{ flex: 1 }}><Field label={`الخيار ${k + 1}`} value={o} onChangeText={(v) => edit(i, { options: x.options.map((y, m) => (m === k ? v : y)) })} /></View>
            </Row>
          ))}
          <Field label="أين الجواب؟ (يظهر عند الخطأ)" placeholder="المادة 12" value={x.hint} onChangeText={(v) => edit(i, { hint: v })} />
        </View>
      ))}
      <Btn testID="gate-add" small variant="outline" icon="add" title="إضافة سؤال" onPress={() => setQs((l) => [...l, BLANK])} />
      <Row style={{ gap: S.sm }}>
        <View style={{ flex: 1 }}><Btn testID="gate-save" title="حفظ" onPress={save} loading={busy} /></View>
        <View style={{ flex: 1 }}><Btn title="إلغاء" variant="outline" onPress={onClose} /></View>
      </Row>
    </View>
  );
}
