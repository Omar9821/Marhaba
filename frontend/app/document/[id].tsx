import { useLocalSearchParams } from "expo-router";
import { useEffect, useState } from "react";
import { View } from "react-native";

import { api } from "@/src/api";
import { DocumentView } from "@/src/components/document-view";
import { stamp } from "@/src/format";
import { useTheme } from "@/src/theme";
import { MyDocument } from "@/src/types";
import { Btn, Card, ErrorView, Header, Loading, S, T, useToast } from "@/src/ui";

export default function DocumentScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const { colors } = useTheme();
  const toast = useToast();
  const [doc, setDoc] = useState<MyDocument | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let alive = true;
    api.get("/me/documents").then((l: MyDocument[]) => {
      const d = l.find((x) => x.id === id);
      if (!alive) return;
      if (d) setDoc(d); else setErr("الوثيقة غير متاحة لمنصبك");
    }).catch((e: any) => { if (alive) setErr(e?.message || "تعذر التحميل"); });
    return () => { alive = false; };
  }, [id, tick]);

  const ack = async () => {
    if (!doc) return;
    setBusy(true);
    try { const r = await api.post(`/documents/${id}/ack`, { version: doc.version }); setDoc({ ...doc, ack_at: r.ack_at }); toast("سُجِّل اطلاعك"); }
    catch (e: any) { toast(e?.message || "تعذر التسجيل", "error"); if (e?.status === 409) setTick((t) => t + 1); }
    finally { setBusy(false); }
  };

  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header back title={doc?.title ?? "وثيقة"} subtitle="للاطلاع فقط — تحمل اسمك" />
      {err ? <ErrorView message={err} onRetry={() => { setErr(null); setTick((t) => t + 1); }} /> : !doc ? <Loading /> : (
        <DocumentView doc={doc} footer={
          <Card style={{ gap: S.sm }}>
            {doc.ack_at ? <T testID="doc-acked" variant="label" color="success">اطلعت على هذه الوثيقة: {stamp(doc.ack_at)}</T> : (
              <>
                <T variant="caption">بالضغط على الزر أؤكد أنني قرأت هذه الوثيقة. يُسجَّل اسمك والتاريخ والساعة.</T>
                <Btn testID="doc-ack" title="اطلعت عليها" icon="checkmark-circle-outline" onPress={ack} loading={busy} />
              </>
            )}
          </Card>} />
      )}
    </View>
  );
}
