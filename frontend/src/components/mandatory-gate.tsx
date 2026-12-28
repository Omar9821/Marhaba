import { useCallback, useEffect, useRef, useState } from "react";
import { Platform, Pressable, ScrollView, StyleSheet, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { DocumentView } from "@/src/components/document-view";
import { docsChanged } from "@/src/docs-bus";
import { useTheme } from "@/src/theme";
import { GateDoc } from "@/src/types";
import { Btn, Card, Icon, Loading, Pill, R, Row, S, T, useToast } from "@/src/ui";

const WAIT_MS = 8000;

/**
 * الوثائق الإلزامية: تغطي التطبيق كله إلى أن يطّلع العامل عليها ويجيب عن أسئلتها.
 * عند انقطاع الاتصال أو بطء الخادم لا يُحبس العامل خارج لوحته: يُعاد التحقق عند عودته إلى التطبيق.
 */
export function MandatoryGate() {
  const { user } = useAuth();
  const who = user && user.role !== "admin" && user.role !== "owner" && user.employee_id ? user.id : null;
  return who ? <Gate key={who} /> : null;
}

function Gate() {
  const { user, logout } = useAuth();
  const { colors } = useTheme();
  const insets = useSafeAreaInsets();
  const toast = useToast();
  const [docs, setDocs] = useState<GateDoc[] | null>(null);      // null = لم يُعرف بعد
  const [reading, setReading] = useState<string | null>(null);
  const [answers, setAnswers] = useState<Record<string, number>>({});
  const [wrong, setWrong] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);

  const check = useCallback(async () => {
    try {
      const r = await api.get("/me/gate");
      if (alive.current) setDocs(r.items);
    } catch { if (alive.current) setDocs((d) => d ?? []); }
  }, []);

  useEffect(() => {
    alive.current = true;
    const first = setTimeout(check, 0);
    const t = setTimeout(() => setDocs((d) => d ?? []), WAIT_MS);
    return () => { alive.current = false; clearTimeout(first); clearTimeout(t); };
  }, [check]);

  // وثيقة إلزامية نُشرت والتطبيق مفتوح في الخلفية، أو تعذّر التحقق أول مرة
  const idle = !docs?.length;
  useEffect(() => {
    if (!idle || Platform.OS !== "web") return;
    const f = () => { if (!document.hidden) check(); };
    document.addEventListener("visibilitychange", f);
    return () => document.removeEventListener("visibilitychange", f);
  }, [idle, check]);

  if (docs && !docs.length) return null;
  const cover = [StyleSheet.absoluteFill, { backgroundColor: colors.surfaceSecondary, zIndex: 50 }];
  if (!docs) return <View style={cover}><Loading /></View>;

  const doc = docs.find((d) => d.id === reading);
  const ack = async (d: GateDoc) => {
    setBusy(true);
    try {
      const r = await api.post(`/documents/${d.id}/ack`, { version: d.version });
      docsChanged();      // بطاقات «تنتظر اطلاعك» خلف هذه الشاشة
      const next = docs.map((x) => (x.id === d.id ? { ...x, ack_at: r.ack_at } : x)).filter((x) => !x.ack_at || x.quiz.length);
      setDocs(next); setReading(null); toast("سُجِّل اطلاعك");
    } catch (e: any) { toast(e?.message || "تعذر التسجيل", "error"); if (e?.status === 409 || e?.status === 404) { setReading(null); check(); } }
    finally { setBusy(false); }
  };

  if (doc) {
    return (
      <View style={cover} testID="gate-doc">
        <Row style={{ paddingTop: insets.top + S.sm, paddingBottom: S.sm, paddingHorizontal: S.md, gap: S.sm, backgroundColor: colors.surface, alignItems: "center" }}>
          <Pressable testID="gate-doc-close" onPress={() => setReading(null)} style={{ width: 44, height: 44, alignItems: "center", justifyContent: "center" }}><Icon name="arrow-forward" size={24} color={colors.onSurface} /></Pressable>
          <T variant="h3" style={{ flex: 1 }} numberOfLines={2}>{doc.title}</T>
        </Row>
        <DocumentView doc={doc} footer={
          <Card style={{ gap: S.sm }}>
            {doc.ack_at ? <Btn testID="gate-back" title="رجوع إلى الأسئلة" onPress={() => setReading(null)} /> : (
              <>
                <T variant="caption">بالضغط على الزر أؤكد أنني قرأت هذه الوثيقة. يُسجَّل اسمك والتاريخ والساعة.</T>
                <Btn testID="gate-ack" title="اطلعت عليها" icon="checkmark-circle-outline" onPress={() => ack(doc)} loading={busy} />
              </>
            )}
          </Card>} />
      </View>
    );
  }

  const unread = docs.filter((d) => !d.ack_at);
  const qs = docs.flatMap((d) => d.quiz.map((q) => ({ ...q, doc: d })));
  const left = qs.filter((q) => answers[q.id] === undefined).length;
  const send = async () => {
    setBusy(true);
    try {
      const r = await api.post("/me/gate/quiz", { items: docs.filter((d) => d.quiz.length).map((d) => ({ document_id: d.id, version: d.version, answers: Object.fromEntries(d.quiz.map((q) => [q.id, answers[q.id]])) })) });
      if (r.passed) { toast("أحسنت، إجاباتك صحيحة"); setDocs([]); return; }
      const w: Record<string, string> = Object.fromEntries(r.wrong.map((x: { id: string; hint: string }) => [x.id, x.hint]));
      if (r.wrong.some((x: { id: string }) => !qs.some((q) => q.id === x.id))) { setAnswers({}); await check(); }      // تغيّرت الأسئلة أثناء الإجابة
      setWrong(w);
      setAnswers((a) => Object.fromEntries(Object.entries(a).filter(([k]) => !(k in w))));
    } catch (e: any) { toast(e?.message || "تعذر الإرسال", "error"); if (e?.status) check(); }
    finally { setBusy(false); }
  };

  return (
    <View style={cover} testID="gate">
      <ScrollView contentContainerStyle={{ padding: S.lg, paddingTop: insets.top + S.lg, paddingBottom: insets.bottom + S.xxl, gap: S.md, width: "100%", maxWidth: 720, alignSelf: "center" }}>
        <T variant="h1">مرحبًا {user?.name}</T>
        <T color="muted">{unread.length ? "قبل دخول لوحتك، اقرأ الوثائق التالية ثم أجب عن أسئلة قصيرة عنها." : "بقيت خطوة واحدة: أجب عن الأسئلة ثم تدخل لوحتك."}</T>
        {docs.map((d) => (
          <Card key={d.id} style={{ gap: S.sm }} testID={`gate-item-${d.id}`}>
            <Row style={{ gap: S.sm }}><Icon name="document-text-outline" size={22} color={colors.brandPrimary} /><T variant="h3" style={{ flex: 1 }}>{d.title}</T></Row>
            <Row style={{ justifyContent: "space-between", gap: S.sm, alignItems: "center" }}>
              <Pill label={d.ack_at ? "اطلعت عليها" : "تنتظر اطلاعك"} tone={d.ack_at ? "success" : "warning"} />
              <Btn testID={`gate-open-${d.id}`} small variant={d.ack_at ? "outline" : "primary"} title={d.ack_at ? "إعادة القراءة" : "فتح وقراءة"} onPress={() => setReading(d.id)} />
            </Row>
          </Card>
        ))}
        {unread.length ? null : (
          <>
            {Object.keys(wrong).length ? <T variant="label" color="error" testID="gate-wrong">{Object.keys(wrong).length === 1 ? "إجابة واحدة تحتاج مراجعة." : `عدد الإجابات التي تحتاج مراجعة: ${Object.keys(wrong).length}.`} راجع الوثيقة ثم أعد المحاولة.</T> : null}
            {qs.map((q, i) => (
              <Card key={q.id} style={{ gap: S.sm, borderWidth: 1, borderColor: q.id in wrong ? colors.error : colors.border }} testID={`gate-q-${i}`}>
                <T variant="caption">السؤال {i + 1} من {qs.length} · {q.doc.title}</T>
                <T variant="h3">{q.q}</T>
                {q.id in wrong ? <T variant="label" color="error">إجابة غير صحيحة{wrong[q.id] ? ` — راجع ${wrong[q.id]}` : ""}</T> : null}
                {q.options.map((o) => {
                  const on = answers[q.id] === o.k;
                  return (
                    <Pressable key={o.k} testID={`gate-q-${i}-o-${o.k}`} accessibilityRole="radio" accessibilityState={{ checked: on }} onPress={() => setAnswers((a) => ({ ...a, [q.id]: o.k }))}
                      style={{ minHeight: 48, borderRadius: R.md, borderWidth: on ? 2 : 1, borderColor: on ? colors.brandPrimary : colors.border, backgroundColor: on ? colors.brandTertiary : colors.surface, padding: S.md, flexDirection: "row-reverse", alignItems: "center", gap: S.sm }}>
                      <Icon name={on ? "radio-button-on" : "radio-button-off"} size={20} color={on ? colors.brandPrimary : colors.muted} />
                      <T style={{ flex: 1 }}>{o.t}</T>
                    </Pressable>
                  );
                })}
              </Card>
            ))}
            <Btn testID="gate-send" title={left ? `بقي ${left} دون إجابة` : "إرسال الإجابات ودخول لوحتي"} disabled={!!left} loading={busy} onPress={send} />
          </>
        )}
        <Btn testID="gate-logout" small variant="ghost" icon="log-out-outline" title="تسجيل الخروج" onPress={logout} style={{ backgroundColor: "transparent" }} />
      </ScrollView>
    </View>
  );
}
