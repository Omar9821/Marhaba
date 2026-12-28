import { useRouter } from "expo-router";
import { useEffect } from "react";

import { useAuth } from "@/src/auth";
import { onDocsChanged } from "@/src/docs-bus";
import { useApi } from "@/src/hooks";
import { MyDocument } from "@/src/types";
import { Btn, Card, Pill, Row, S, T } from "@/src/ui";

/** بطاقة «وثائقي»: تظهر للعامل (ولمسؤول الفريق) إن كانت لمنصبه وثائق، وتنبّه إلى ما لم يطّلع عليه بعد. */
export function MyDocsCard() {
  const { user } = useAuth();
  const router = useRouter();
  const q = useApi<MyDocument[]>(user?.employee_id ? "/me/documents" : null);
  const { reload } = q;
  useEffect(() => onDocsChanged(() => { reload(); }), [reload]);
  const n = (q.data ?? []).filter((d) => !d.ack_at).length;
  if (!q.data?.length) return null;
  return (
    <Card style={{ gap: S.sm }} testID="my-docs-card">
      <Row style={{ justifyContent: "space-between", gap: S.sm }}>
        <T variant="h3">وثائق منصبي</T>
        <Pill label={n ? `${n} تنتظر اطلاعك` : "اطلعت على الكل"} tone={n ? "warning" : "success"} />
      </Row>
      <Btn testID="my-docs-open" small variant={n ? "primary" : "outline"} icon="document-text-outline" title="فتح الوثائق" onPress={() => router.push("/documents" as any)} />
    </Card>
  );
}
