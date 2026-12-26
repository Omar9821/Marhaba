import { useState } from "react";
import { ScrollView, View } from "react-native";

import { api } from "@/src/api";
import { PickedFile, pickFiles } from "@/src/files";
import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { Btn, Card, Chip, ErrorView, Field, Header, Loading, Row, S, T, useToast } from "@/src/ui";

type Opt = { id: string; name: string; positions: string[]; documents: { title: string; version: number }[] };
const flip = (l: string[], x: string) => (l.includes(x) ? l.filter((y) => y !== x) : [...l, x]);

/** المسؤول العام: نشر وثيقة واحدة في عدة فروع دفعة واحدة، حسب اسم المنصب. */
export default function HubDocuments() {
  const { colors } = useTheme();
  const toast = useToast();
  const q = useApi<Opt[]>("/hub/documents/options");
  const [branches, setBranches] = useState<string[]>([]);
  const [pos, setPos] = useState<string[]>([]);
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<PickedFile | null>(null);
  const [busy, setBusy] = useState(false);
  const chosen = (q.data ?? []).filter((b) => branches.includes(b.id));
  const names = [...new Set(chosen.flatMap((b) => b.positions))].sort();
  const missing = (n: string) => chosen.filter((b) => !b.positions.includes(n)).map((b) => b.name);
  const picked = pos.filter((p) => names.includes(p));
  const pick = async () => {
    try { const x = (await pickFiles())[0]; if (x) { setFile(x); setTitle(x.name.replace(/\.[^.]+$/, "").replace(/_/g, " ")); } } catch (e: any) { toast(e?.message || "تعذر اختيار الملف", "error"); }
  };
  const publish = async () => {
    if (!file) return toast("اختر الملف", "error");
    if (!branches.length) return toast("اختر فرعًا واحدًا على الأقل", "error");
    if (!picked.length) return toast("اختر المنصب", "error");
    setBusy(true);
    try {
      const r = await api.post("/hub/documents", { title, branch_ids: branches, position_names: picked, file: { name: file.name, type: file.type, data: file.data } });
      toast(r.map((x: any) => `${x.branch}: ${x.employees} عامل`).join(" · ")); setFile(null); setTitle(""); setPos([]); await q.reload();
    } catch (e: any) { toast(e?.message || "تعذر النشر", "error"); } finally { setBusy(false); }
  };
  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header back title="نشر وثيقة للفروع" subtitle="العنوان نفسه = نسخة جديدة من الوثيقة" />
      <ScrollView keyboardShouldPersistTaps="handled" contentContainerStyle={{ padding: S.lg, gap: S.md }}>
        {q.loading ? <Loading /> : q.error && !q.data ? <ErrorView message={q.error} onRetry={q.refresh} /> : (
          <Card style={{ gap: S.md }}>
            <Btn testID="hdoc-pick" variant="outline" icon="attach" title={file ? file.name : "1. اختيار ملف PDF أو صورة"} onPress={pick} />
            <Field testID="hdoc-title" label="العنوان" value={title} onChangeText={setTitle} />
            <T variant="label">2. الفروع</T>
            <Row style={{ gap: S.sm, flexWrap: "wrap" }}>{(q.data ?? []).map((b) => <Chip key={b.id} testID={`hdoc-b-${b.id}`} label={b.name} selected={branches.includes(b.id)} onPress={() => setBranches(flip(branches, b.id))} />)}</Row>
            {chosen.length ? <T variant="label">3. المنصب</T> : null}
            <Row style={{ gap: S.sm, flexWrap: "wrap" }}>{names.map((n) => <Chip key={n} testID={`hdoc-p-${n}`} label={n} selected={pos.includes(n)} onPress={() => setPos(flip(pos, n))} />)}</Row>
            {picked.filter((n) => missing(n).length).map((n) => <T key={n} variant="caption" color="warning">«{n}» غير موجود في: {missing(n).join("، ")}</T>)}
            <Btn testID="hdoc-publish" title="نشر" icon="cloud-upload-outline" onPress={publish} loading={busy} />
          </Card>
        )}
        {(q.data ?? []).filter((b) => b.documents.length).map((b) => (
          <Card key={b.id} style={{ gap: S.xs }}><T variant="h3">{b.name}</T>{b.documents.map((d) => <T key={d.title} variant="caption">{d.title} · النسخة {d.version}</T>)}</Card>
        ))}
        <T variant="caption">لمعرفة من اطّلع: ادخل الفرع ← الإعدادات ← وثائق العمال.</T>
      </ScrollView>
    </View>
  );
}
