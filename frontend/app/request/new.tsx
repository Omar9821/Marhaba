import { useLocalSearchParams, useRouter } from "expo-router";
import { useState } from "react";
import { KeyboardAvoidingView, Platform, Pressable, ScrollView, View } from "react-native";

import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { todayISO } from "@/src/format";
import { useApi } from "@/src/hooks";
import { useTheme } from "@/src/theme";
import { Employee, RequestKind } from "@/src/types";
import { Btn, Card, Chip, ErrorView, Field, Header, Icon, Loading, Row, S, SwitchRow, T, useToast } from "@/src/ui";

type ToKey = "supervisor" | "manager" | "owner";
const KINDS: { kind: RequestKind; label: string; icon: any; to: ToKey[]; hint: string }[] = [
  { kind: "leave_exit", label: "إذن بالخروج", icon: "exit-outline", to: ["supervisor", "manager"], hint: "لخروج مؤقت أثناء الدوام" },
  { kind: "absence_excuse", label: "تبرير غياب", icon: "document-text-outline", to: ["supervisor", "manager"], hint: "لتبرير غياب أو تأخر مع الوثيقة" },
  { kind: "complaint", label: "شكوى", icon: "alert-circle-outline", to: ["manager", "supervisor", "owner"], hint: "سرّية: تصل لمن تختاره وحده، ويمكنك إرسالها دون اسم" },
  { kind: "question", label: "سؤال / استفسار", icon: "help-circle-outline", to: ["supervisor", "manager", "owner"], hint: "أي سؤال أو اقتراح" },
];
type Recipient = { key: ToKey; label: string; names: string[] };

export default function NewRequest() {
  const { mode } = useLocalSearchParams<{ mode?: string }>();
  const inquiry = mode === "inquiry";
  const { user } = useAuth();
  const router = useRouter();
  const toast = useToast();
  const { colors } = useTheme();
  const [kind, setKind] = useState<RequestKind>(inquiry ? "written_inquiry" : "leave_exit");
  const spec = KINDS.find((k) => k.kind === kind);
  const [to, setTo] = useState<ToKey | null>(null);
  const [anonymous, setAnonymous] = useState(false);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [date, setDate] = useState(todayISO());
  const [from, setFrom] = useState("");
  const [until, setUntil] = useState("");
  const [toDate, setToDate] = useState("");
  const [hasDoc, setHasDoc] = useState(false);
  const [empId, setEmpId] = useState<string | null>(null);
  const [hours, setHours] = useState("48");
  const [busy, setBusy] = useState(false);
  const emps = useApi<Employee[]>(inquiry ? "/employees?include_inactive=false" : null);
  // المستلمون من الخادم: مسؤولو هذا العامل في فرعه هو فقط
  const recips = useApi<Recipient[]>(inquiry ? null : "/requests/recipients");
  const options = (spec?.to ?? []).map((k) => (recips.data ?? []).find((x) => x.key === k)).filter((x): x is Recipient => !!x);
  const effTo: ToKey = options.find((o) => o.key === to)?.key ?? options[0]?.key ?? "manager";
  const optLabel = (o: Recipient) => (o.names.length ? `${o.label}: ${o.names.join("، ")}` : o.label);

  const submit = async () => {
    const fields: any =
      kind === "leave_exit" ? { date, from_time: from, to_time: until }
      : kind === "absence_excuse" ? { from_date: date, to_date: toDate || date, has_document: hasDoc }
      : {};
    setBusy(true);
    try {
      const r = await api.post("/requests", { kind, to: effTo, subject, body, fields, employee_id: inquiry ? empId : undefined, deadline_hours: Number(hours) || 48, anonymous: kind === "complaint" && anonymous });
      toast(inquiry ? "أُرسل الاستفسار الكتابي للعامل" : "تم إرسال الطلب");
      router.replace(`/request/${r.id}` as any);
    } catch (e: any) {
      toast(e?.message || "تعذر الإرسال", "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <KeyboardAvoidingView style={{ flex: 1, backgroundColor: colors.surfaceSecondary }} behavior={Platform.OS === "ios" ? "padding" : undefined}>
      <Header back title={inquiry ? "استفسار كتابي" : "طلب أو نموذج جديد"} subtitle={inquiry ? "يجب على العامل الرد كتابةً خلال المهلة" : `من: ${user?.name ?? ""}`} />
      <ScrollView keyboardShouldPersistTaps="handled" contentContainerStyle={{ padding: S.lg, gap: S.md, paddingBottom: S.xxxl }}>
        {!inquiry ? (
          <Card style={{ gap: S.sm }}>
            <T variant="label">نوع الطلب</T>
            {KINDS.map((k) => (
              <Pressable key={k.kind} testID={`kind-${k.kind}`} onPress={() => setKind(k.kind)} style={{ minHeight: 52, borderRadius: 12, borderWidth: 1, borderColor: kind === k.kind ? colors.brandPrimary : colors.border, backgroundColor: kind === k.kind ? colors.brandTertiary : colors.surface, paddingHorizontal: S.md, justifyContent: "center" }}>
                <Row style={{ gap: S.sm }}>
                  <Icon name={k.icon} size={22} color={colors.brandPrimary} />
                  <View style={{ flex: 1 }}>
                    <T variant="label">{k.label}</T>
                    <T variant="caption">{k.hint}</T>
                  </View>
                </Row>
              </Pressable>
            ))}
          </Card>
        ) : null}

        <Card style={{ gap: S.md }}>
          {inquiry ? (
            <>
              <T variant="label">العامل المعني</T>
              <Row style={{ flexWrap: "wrap", gap: S.sm }}>
                {(emps.data ?? []).map((e) => <Chip key={e.id} testID={`inq-emp-${e.id}`} label={e.full_name} selected={empId === e.id} onPress={() => setEmpId(e.id)} />)}
              </Row>
              <Field testID="req-subject" label="موضوع الاستفسار" value={subject} onChangeText={setSubject} placeholder="مثال: تأخر متكرر عن الدوام" />
              <Field testID="req-body" label="نص الاستفسار" value={body} onChangeText={setBody} multiline style={{ minHeight: 110, textAlignVertical: "top", paddingTop: S.sm }} placeholder="اكتب الوقائع والتواريخ والسؤال المطلوب الرد عنه" />
              <Field testID="req-hours" label="مهلة الرد (بالساعات)" value={hours} onChangeText={setHours} keyboardType="number-pad" hint="المعتاد 48 ساعة" />
            </>
          ) : (
            <>
              <T variant="label">موجَّه إلى{user?.branch?.name ? ` (فرع ${user.branch.name})` : ""}</T>
              {recips.loading ? <Loading /> : recips.error && !recips.data ? <ErrorView message={recips.error} onRetry={recips.reload} /> : (
                <Row style={{ gap: S.sm, flexWrap: "wrap" }}>
                  {options.map((o) => <Chip key={o.key} testID={`to-${o.key}`} label={optLabel(o)} selected={effTo === o.key} onPress={() => setTo(o.key)} />)}
                </Row>
              )}

              {kind === "leave_exit" ? (
                <>
                  <Field testID="req-date" label="تاريخ الخروج (سنة-شهر-يوم)" value={date} onChangeText={setDate} />
                  <Row style={{ gap: S.sm }}>
                    <View style={{ flex: 1 }}><Field testID="req-from" label="من الساعة" value={from} onChangeText={setFrom} placeholder="10:00" /></View>
                    <View style={{ flex: 1 }}><Field testID="req-until" label="إلى الساعة" value={until} onChangeText={setUntil} placeholder="12:00" /></View>
                  </Row>
                </>
              ) : null}
              {kind === "absence_excuse" ? (
                <>
                  <Row style={{ gap: S.sm }}>
                    <View style={{ flex: 1 }}><Field testID="req-date" label="من تاريخ" value={date} onChangeText={setDate} /></View>
                    <View style={{ flex: 1 }}><Field testID="req-todate" label="إلى تاريخ" value={toDate} onChangeText={setToDate} placeholder="اختياري" /></View>
                  </Row>
                  <SwitchRow testID="req-doc" label="لديّ وثيقة تثبت العذر" hint="تُقدَّم للمسؤول في أجل أقصاه المحدّد قانونًا" value={hasDoc} onChange={setHasDoc} />
                </>
              ) : null}
              {kind === "complaint" ? (
                <SwitchRow testID="req-anonymous" label="إرسال دون اسم" hint={anonymous ? "لن يظهر اسمك ولا منصبك لأي مستلم، وستصلك الردود هنا في حسابك" : "سيظهر اسمك للمستلم"} value={anonymous} onChange={setAnonymous} />
              ) : null}
              {kind === "complaint" || kind === "question" ? <Field testID="req-subject" label="الموضوع" value={subject} onChangeText={setSubject} /> : null}
              <Field testID="req-body" label={kind === "leave_exit" || kind === "absence_excuse" ? "السبب" : "التفاصيل"} value={body} onChangeText={setBody} multiline style={{ minHeight: 110, textAlignVertical: "top", paddingTop: S.sm }} />
            </>
          )}
        </Card>
        <Btn testID="req-submit" title={inquiry ? "إرسال الاستفسار" : "إرسال الطلب"} icon="send-outline" onPress={submit} loading={busy} disabled={!inquiry && !recips.data} />
      </ScrollView>
    </KeyboardAvoidingView>
  );
}
