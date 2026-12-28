import { useState } from "react";
import { Pressable, ScrollView, View } from "react-native";

import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { DocGateEditor } from "@/src/components/doc-gate-editor";
import { PickedFile, pickFiles } from "@/src/files";
import { stamp } from "@/src/format";
import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { Position, StaffDocument } from "@/src/types";
import { Btn, Card, Chip, ConfirmSheet, EmptyState, ErrorView, Field, Header, Loading, Pill, Row, S, T, useToast } from "@/src/ui";

const EMPTY = { id: "", title: "", position_ids: [] as string[] };

/** المسيّر: نشر الوثائق حسب المنصب ومتابعة من اطّلع عليها. */
export default function DocumentsAdmin() {
  const { colors } = useTheme();
  const { user } = useAuth();
  const toast = useToast();
  const q = useApi<StaffDocument[]>("/documents");
  const pos = useApi<Position[]>("/positions");
  const [f, setF] = useState<typeof EMPTY | null>(null);
  const [file, setFile] = useState<PickedFile | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [del, setDel] = useState<StaffDocument | null>(null);
  const [gate, setGate] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const start = (d?: StaffDocument) => { setFile(null); setF(d ? { id: d.id, title: d.title, position_ids: d.position_ids } : EMPTY); };
  const pick = async () => {
    try { const x = (await pickFiles())[0]; if (x) { setFile(x); setF((s) => (s && !s.title ? { ...s, title: x.name.replace(/\.[^.]+$/, "").replace(/_/g, " ") } : s)); } }
    catch (e: any) { toast(e?.message || "تعذر اختيار الملف", "error"); }
  };
  const save = async () => {
    if (!f) return;
    if (!f.title.trim()) return toast("اكتب عنوان الوثيقة", "error");
    if (!f.id && !file) return toast("اختر ملف PDF أو صورة", "error");
    setBusy(true);
    try {
      const body = { title: f.title.trim(), position_ids: f.position_ids, file: file ? { name: file.name, type: file.type, data: file.data } : undefined };
      await (f.id ? api.put(`/documents/${f.id}`, body) : api.post("/documents", body));
      toast(file ? "نُشرت الوثيقة وأُشعر العمال المعنيون" : "تم الحفظ"); setF(null); await q.reload();
    } catch (e: any) { toast(e?.message || "تعذر النشر", "error"); } finally { setBusy(false); }
  };
  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header back title="وثائق العمال" subtitle={user?.branch?.name ? `خاصة بفرع ${user.branch.name}` : undefined} />
      <ScrollView keyboardShouldPersistTaps="handled" contentContainerStyle={{ padding: S.lg, gap: S.md }}>
        {!f ? <Btn testID="doc-new" title="نشر وثيقة" icon="cloud-upload-outline" onPress={() => start()} /> : (
          <Card style={{ gap: S.md }}>
            <T variant="h3">{f.id ? "تعديل الوثيقة" : "وثيقة جديدة"}</T>
            <Btn testID="doc-pick" variant="outline" icon="attach" title={file ? file.name : f.id ? "استبدال الملف (نسخة جديدة)" : "اختيار ملف PDF أو صورة"} onPress={pick} />
            {f.id && file ? <T variant="caption" color="warning">سيُطلب من العمال الاطلاع من جديد، ويبقى سجل النسخة السابقة محفوظًا.</T> : null}
            <Field testID="doc-title" label="العنوان" value={f.title} onChangeText={(v) => setF({ ...f, title: v })} />
            <T variant="label">المناصب المعنية</T>
            <Row style={{ gap: S.sm, flexWrap: "wrap" }}>
              <Chip testID="doc-pos-all" label="كل المناصب" selected={!f.position_ids.length} onPress={() => setF({ ...f, position_ids: [] })} />
              {(pos.data ?? []).map((p) => <Chip key={p.id} testID={`doc-pos-${p.id}`} label={p.name} selected={f.position_ids.includes(p.id)}
                onPress={() => setF({ ...f, position_ids: f.position_ids.includes(p.id) ? f.position_ids.filter((x) => x !== p.id) : [...f.position_ids, p.id] })} />)}
            </Row>
            <Row style={{ gap: S.sm }}>
              <View style={{ flex: 1 }}><Btn testID="doc-save" title={f.id ? "حفظ" : "نشر"} onPress={save} loading={busy} /></View>
              <View style={{ flex: 1 }}><Btn title="إلغاء" variant="outline" onPress={() => setF(null)} /></View>
            </Row>
          </Card>
        )}
        {q.loading ? <Loading /> : q.error && !q.data ? <ErrorView message={q.error} onRetry={q.refresh} /> : null}
        {q.data?.length === 0 ? <EmptyState icon="document-text-outline" title="لا توجد وثائق منشورة" /> : null}
        {(q.data ?? []).map((d) => {
          const done = d.people.filter((p) => p.at).length;
          const test = d.mandatory && d.ask > 0 && d.quiz.length > 0;
          const passed = d.people.filter((p) => p.passed_at).length;
          return (
            <Card key={d.id} style={{ gap: S.sm }} testID={`adoc-${d.id}`}>
              <T variant="h3">{d.title}</T>
              <T variant="caption">{d.positions.length ? d.positions.join("، ") : "كل المناصب"} · {d.pages} صفحة · النسخة {d.version}</T>
              {d.mandatory ? <Pill label={test ? `إلزامية عند الدخول — اجتاز الأسئلة ${passed} من ${d.people.length}` : "إلزامية عند الدخول — اطلاع فقط"} tone="brand" /> : null}
              <Pressable onPress={() => setOpen(open === d.id ? null : d.id)}><Pill label={`اطّلع ${done} من ${d.people.length} — ${open === d.id ? "إخفاء" : "عرض الأسماء"}`} tone={done === d.people.length ? "success" : "warning"} /></Pressable>
              {open === d.id ? d.people.map((p) => (
                <Row key={p.employee_id} style={{ justifyContent: "space-between", gap: S.sm }}>
                  <T variant="label" style={{ flex: 1 }}>{p.name}</T><T variant="caption" color={p.at && (!test || p.passed_at) ? "success" : "warning"}>{!p.at ? "لم يطّلع بعد" : !test ? stamp(p.at) : p.passed_at ? `اجتاز ${stamp(p.passed_at)}${p.attempts > 1 ? ` (${p.attempts} محاولات)` : ""}` : p.attempts ? `اطّلع، لم يجتز بعد (المحاولات: ${p.attempts})` : "اطّلع، لم يجب بعد"}</T>
                </Row>
              )) : null}
              {gate === d.id ? <DocGateEditor doc={d} onClose={() => setGate(null)} onSaved={() => { setGate(null); q.reload(); }} />
                : <Btn testID={`doc-gate-${d.id}`} small variant="secondary" icon="lock-closed-outline" title="الإلزام عند الدخول والأسئلة" onPress={() => setGate(d.id)} />}
              <Row style={{ gap: S.sm }}>
                <View style={{ flex: 1 }}><Btn small variant="outline" icon="create-outline" title="تعديل" onPress={() => start(d)} /></View>
                <View style={{ flex: 1 }}><Btn small variant="ghost" icon="archive-outline" title="إيقاف النشر" onPress={() => setDel(d)} /></View>
              </Row>
            </Card>
          );
        })}
      </ScrollView>
      <ConfirmSheet visible={!!del} title="إيقاف النشر" message={`لن تظهر «${del?.title ?? ""}» للعمال بعد الآن. يبقى سجل من اطّلع عليها محفوظًا.`} confirmLabel="إيقاف النشر" onClose={() => setDel(null)}
        onConfirm={async () => { try { await api.del(`/documents/${del!.id}`); await q.reload(); } catch (e: any) { toast(e?.message || "تعذر التنفيذ", "error"); } setDel(null); }} />
    </View>
  );
}
