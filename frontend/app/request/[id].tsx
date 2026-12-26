import { useLocalSearchParams, useRouter } from "expo-router";
import { useState } from "react";
import { KeyboardAvoidingView, Platform, ScrollView, View } from "react-native";

import { api } from "@/src/api";
import { STATUS_TONE } from "@/src/components/inbox";
import { dayLabel } from "@/src/format";
import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { RequestDetail } from "@/src/types";
import { Btn, Card, Chip, EmptyState, ErrorView, Field, Header, Loading, Pill, Row, S, T, useToast } from "@/src/ui";

function when(iso: string) {
  return `${dayLabel(iso.slice(0, 10))} · ${new Date(iso).toLocaleTimeString("ar-DZ", { hour: "2-digit", minute: "2-digit" })}`;
}

function FieldsView({ r }: { r: RequestDetail }) {
  const f = r.fields || {};
  const rows: [string, string][] = [];
  if (r.kind === "leave_exit") rows.push(["التاريخ", f.date], ["من", f.from_time], ["إلى", f.to_time || "—"]);
  if (r.kind === "absence_excuse") rows.push(["من تاريخ", f.from_date], ["إلى تاريخ", f.to_date], ["وثيقة مثبتة", f.has_document ? "نعم" : "لا"]);
  if (r.kind === "written_inquiry" && r.due_at) rows.push(["آخر أجل للرد", when(r.due_at)]);
  return (
    <>
      {rows.map(([k, v]) => <Row key={k} style={{ justifyContent: "space-between" }}><T variant="caption">{k}</T><T variant="label">{v}</T></Row>)}
    </>
  );
}

export default function RequestScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const { colors } = useTheme();
  const toast = useToast();
  const router = useRouter();
  const q = useApi<RequestDetail>(`/requests/${id}`);
  const [text, setText] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const r = q.data;
  const [skip, setSkip] = useState<string[]>([]);   // أيام استثناها المسيّر من الإلغاء
  const absences = r?.absences ?? [];
  const openDays = absences.filter((a) => !a.closed);
  const picked = openDays.filter((a) => !skip.includes(a.date)).map((a) => a.date);

  const act = async (fn: () => Promise<any>, ok: string) => {
    setBusy(true);
    try { await fn(); toast(ok); setText(""); setNote(""); await q.reload(); } catch (e: any) { toast(e?.message || "تعذر التنفيذ", "error"); } finally { setBusy(false); }
  };
  const decide = (decision: string, ok: string) => act(() => api.post(`/requests/${id}/decide`, { decision, note }), ok);

  return (
    <KeyboardAvoidingView style={{ flex: 1, backgroundColor: colors.surfaceSecondary }} behavior={Platform.OS === "ios" ? "padding" : undefined}>
      <Header back title={r ? r.kind_label : "الطلب"} subtitle={r?.ref} />
      <ScrollView keyboardShouldPersistTaps="handled" contentContainerStyle={{ padding: S.lg, gap: S.md, paddingBottom: S.xxxl }}>
        {q.loading ? <Loading /> : q.error && !r ? <ErrorView message={q.error} onRetry={q.reload} /> : null}
        {!q.loading && !r && !q.error ? <EmptyState title="الطلب غير موجود" /> : null}
        {r ? (
          <>
            <Card style={{ gap: S.sm }}>
              <Row style={{ justifyContent: "space-between", gap: S.sm }}>
                <T variant="h2" style={{ flex: 1 }}>{r.subject}</T>
                <Pill label={r.status_label} tone={STATUS_TONE[r.status]} />
              </Row>
              <T variant="caption">{r.employee_name}{r.position_name ? ` · ${r.position_name}` : ""} · {when(r.created_at)}</T>
              {r.to_label ? <T variant="caption">موجَّه إلى: {r.to_label}</T> : null}
              {r.anonymous ? <Pill label={r.is_mine ? "أُرسلت دون اسم — لا يرى المستلم هويتك" : "شكوى مجهولة المصدر"} tone="muted" /> : null}
              {r.overdue ? <Pill label="تجاوز مهلة الرد" tone="error" /> : null}
              <View style={{ height: 1, backgroundColor: colors.divider }} />
              <FieldsView r={r} />
            </Card>

            <T variant="h3">المراسلات والقرارات</T>
            {r.thread.length === 0 ? <T variant="caption">لا توجد ردود بعد.</T> : null}
            {r.thread.map((m) => {
              const staff = m.by_role === "admin" || m.by_role === "inspector" || m.by_role === "owner";
              return (
                <View key={m.id} testID={`thread-${m.id}`} style={{ alignSelf: m.type === "decision" ? "stretch" : staff ? "flex-start" : "flex-end", maxWidth: m.type === "decision" ? "100%" : "88%" }}>
                  <Card style={{ gap: S.xs, padding: S.md, backgroundColor: m.type === "decision" ? colors.warningSoft : staff ? colors.surface : colors.brandTertiary }}>
                    <T variant="caption">{m.by_name} · {when(m.at)}</T>
                    <T>{m.text}</T>
                  </Card>
                </View>
              );
            })}

            {r.can_reply ? (
              <Card style={{ gap: S.sm }}>
                <Field testID="reply-text" label={r.kind === "written_inquiry" && !r.can_decide ? "ردّك الكتابي" : "إضافة ردّ"} value={text} onChangeText={setText} multiline style={{ minHeight: 80, textAlignVertical: "top", paddingTop: S.sm }} />
                <Btn testID="reply-send" title="إرسال الرد" icon="send-outline" loading={busy} onPress={() => (text.trim() ? act(() => api.post(`/requests/${id}/reply`, { text }), "تم إرسال الرد") : toast("اكتب الرد أولاً", "error"))} />
              </Card>
            ) : null}

            {r.can_decide || r.can_close ? (
              <Card style={{ gap: S.sm }}>
                <T variant="label">قرار الإدارة</T>
                <Field testID="decide-note" label="ملاحظة (اختياري)" value={note} onChangeText={setNote} />
                {r.can_decide && r.status !== "approved" ? (
                  <Row style={{ gap: S.sm }}>
                    <View style={{ flex: 1 }}><Btn testID="decide-approve" title="موافقة" icon="checkmark-circle-outline" loading={busy} onPress={() => decide("approved", "تمت الموافقة")} /></View>
                    <View style={{ flex: 1 }}><Btn testID="decide-reject" variant="danger" title="رفض" icon="close-circle-outline" loading={busy} onPress={() => decide("rejected", "تم الرفض")} /></View>
                  </Row>
                ) : null}
                {r.can_close ? <Btn testID="decide-close" variant="outline" title="إغلاق الطلب" loading={busy} onPress={() => decide("closed", "أُغلق الطلب")} /> : null}
              </Card>
            ) : null}
            {absences.length ? (
              <Card style={{ gap: S.sm }} testID="absence-card">
                <T variant="label">مخالفة غياب مسجَّلة رغم قبول التبرير</T>
                <T variant="caption">اختر الأيام التي تُلغى فيها مخالفة الغياب. بقية مخالفات اليوم والخسائر لا تتغير، ويُعاد حساب الأداء.</T>
                <Row style={{ gap: S.sm, flexWrap: "wrap" }}>
                  {openDays.map((a) => <Chip key={a.date} testID={`absence-${a.date}`} label={dayLabel(a.date)} selected={picked.includes(a.date)}
                    onPress={() => setSkip((s) => (s.includes(a.date) ? s.filter((x) => x !== a.date) : [...s, a.date]))} />)}
                </Row>
                {openDays.length < absences.length ? <T variant="caption" color="warning">أيام في شهر مغلق (افتح الشهر أولًا): {absences.filter((a) => a.closed).map((a) => dayLabel(a.date)).join("، ")}</T> : null}
                {openDays.length ? <Btn testID="absence-clear" title="إلغاء مخالفة الغياب" icon="checkmark-done-outline" loading={busy} disabled={!picked.length}
                  onPress={() => act(() => api.post(`/requests/${id}/clear-absence`, { dates: picked }), "أُلغيت مخالفة الغياب")} /> : null}
              </Card>
            ) : null}
            {r.can_withdraw ? <Btn testID="withdraw" variant="outline" title="سحب الطلب" loading={busy} onPress={() => act(() => api.post(`/requests/${id}/withdraw`), "تم سحب الطلب").then(() => router.back())} /> : null}
          </>
        ) : null}
      </ScrollView>
    </KeyboardAvoidingView>
  );
}
