import { useRouter } from "expo-router";
import { ScrollView, View } from "react-native";
import { Pressable } from "react-native";

import { useApi } from "@/src/hooks";
import { stamp } from "@/src/format";
import { useTheme } from "@/src/theme";
import { MyDocument } from "@/src/types";
import { Card, EmptyState, ErrorView, Header, Icon, Loading, Pill, Row, S, T } from "@/src/ui";

export default function MyDocuments() {
  const { colors } = useTheme();
  const router = useRouter();
  const q = useApi<MyDocument[]>("/me/documents");
  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header back title="وثائق منصبي" subtitle="للاطلاع داخل التطبيق فقط" />
      <ScrollView contentContainerStyle={{ padding: S.lg, gap: S.md }}>
        {q.loading ? <Loading /> : q.error && !q.data ? <ErrorView message={q.error} onRetry={q.refresh} /> : null}
        {q.data?.length === 0 ? <EmptyState icon="document-text-outline" title="لا توجد وثائق لمنصبك" /> : null}
        {(q.data ?? []).map((d) => (
          <Pressable key={d.id} testID={`doc-${d.id}`} onPress={() => router.push(`/document/${d.id}` as any)}>
            <Card style={{ gap: S.sm }}>
              <Row style={{ gap: S.sm }}><Icon name="document-text-outline" size={22} color={colors.brandPrimary} /><T variant="h3" style={{ flex: 1 }}>{d.title}</T></Row>
              <Pill label={d.ack_at ? `اطلعت عليها: ${stamp(d.ack_at)}` : "تنتظر اطلاعك"} tone={d.ack_at ? "success" : "warning"} />
            </Card>
          </Pressable>
        ))}
      </ScrollView>
    </View>
  );
}
