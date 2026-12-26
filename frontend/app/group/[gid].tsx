import { useLocalSearchParams } from "expo-router";
import { useCallback, useEffect, useRef, useState } from "react";
import { KeyboardAvoidingView, Platform, Pressable, ScrollView, TextInput, View } from "react-native";

import { api } from "@/src/api";
import { AttachButton, FileChip, PendingFiles, useAttachments } from "@/src/components/attachments";
import { dayLabel } from "@/src/format";
import { useTheme } from "@/src/theme";
import { FileMeta } from "@/src/types";
import { EmptyState, ErrorView, Header, Icon, Loading, R, Row, S, T, useToast } from "@/src/ui";

type Msg = { id: string; mine: boolean; from_name: string; text: string; files: FileMeta[]; at: string };
type Group = { id: string; name: string; can_manage: boolean; members: { user_id: string; name: string; role_label: string; owner: boolean }[]; messages: Msg[] };

export default function GroupScreen() {
  const { gid, hub } = useLocalSearchParams<{ gid: string; hub?: string }>();
  const base = hub ? "/hub/chat/groups" : "/groups";
  const { colors } = useTheme();
  const toast = useToast();
  const [g, setG] = useState<Group | null>(null);
  const [text, setText] = useState("");
  const att = useAttachments();
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [showMembers, setShowMembers] = useState(false);
  const scroller = useRef<any>(null);

  const load = useCallback(async () => {
    try { setG(await api.get(`${base}/${gid}`)); setErr(null); } catch (e: any) { setErr(e?.message || "تعذر التحميل"); } finally { setLoading(false); }
  }, [gid, base]);
  useEffect(() => { load(); const t = setInterval(load, 8000); return () => clearInterval(t); }, [load]);
  useEffect(() => { setTimeout(() => scroller.current?.scrollToEnd({ animated: true }), 60); }, [g?.messages.length]);

  const send = async () => {
    const t = text.trim();
    if ((!t && !att.files.length) || sending) return;
    setSending(true);
    try { await api.post(`${base}/${gid}/messages`, { text: t, files: att.payload }); setText(""); att.clear(); await load(); }
    catch (e: any) { toast(e?.message || "تعذر الإرسال", "error"); } finally { setSending(false); }
  };

  const msgs = g?.messages ?? [];
  return (
    <KeyboardAvoidingView style={{ flex: 1, backgroundColor: colors.surfaceSecondary }} behavior={Platform.OS === "ios" ? "padding" : undefined}>
      <Header back title={g?.name ?? "مجموعة"} subtitle={g ? `${g.members.length} أعضاء` : undefined}
        right={<Pressable testID="group-members" onPress={() => setShowMembers((s) => !s)}><Icon name="people-outline" size={24} color={colors.brandPrimary} /></Pressable>} />
      {showMembers && g ? (
        <View style={{ padding: S.md, backgroundColor: colors.surface, borderBottomWidth: 1, borderBottomColor: colors.divider }}>
          {g.members.map((m) => <T key={m.user_id} variant="caption">{m.name} · {m.role_label}{m.owner ? " (المنشئ)" : ""}</T>)}
        </View>
      ) : null}
      <ScrollView ref={scroller} contentContainerStyle={{ padding: S.lg, gap: S.sm, paddingBottom: S.xl, flexGrow: 1 }} keyboardShouldPersistTaps="handled">
        {loading ? <Loading /> : err && !g ? <ErrorView message={err} onRetry={load} /> : null}
        {!loading && !err && msgs.length === 0 ? <EmptyState icon="chatbubbles-outline" title="ابدأ المحادثة" subtitle="اكتب رسالة أو أرفق صورة/ملفًا" /> : null}
        {msgs.map((m, i) => {
          const newDay = i === 0 || m.at.slice(0, 10) !== msgs[i - 1].at.slice(0, 10);
          return (
            <View key={m.id}>
              {newDay ? <T variant="caption" style={{ textAlign: "center", marginVertical: S.xs }}>{dayLabel(m.at.slice(0, 10))}</T> : null}
              <View style={{ alignSelf: m.mine ? "flex-end" : "flex-start", maxWidth: "82%", gap: S.xs, backgroundColor: m.mine ? colors.brandPrimary : colors.surface, borderRadius: R.lg, paddingHorizontal: S.md, paddingVertical: S.sm, borderWidth: m.mine ? 0 : 1, borderColor: colors.border }}>
                {!m.mine ? <T variant="caption" style={{ fontWeight: "700" }}>{m.from_name}</T> : null}
                {m.text ? <T style={{ color: m.mine ? colors.onBrandPrimary : colors.onSurface }}>{m.text}</T> : null}
                {m.files.map((f) => <FileChip key={f.id} path={`${base}/${gid}/files/${f.id}`} f={f} mine={m.mine} />)}
                <T variant="caption" style={{ color: m.mine ? colors.onBrandPrimary : colors.muted, opacity: 0.8 }}>{new Date(m.at).toLocaleTimeString("ar-DZ", { hour: "2-digit", minute: "2-digit" })}</T>
              </View>
            </View>
          );
        })}
      </ScrollView>
      <PendingFiles att={att} />
      <Row style={{ gap: S.sm, padding: S.md, backgroundColor: colors.surface, borderTopWidth: 1, borderTopColor: colors.divider, alignItems: "flex-end" }}>
        <AttachButton testID="group-attach" att={att} />
        <TextInput testID="group-input" value={text} onChangeText={setText} placeholder="اكتب رسالة…" placeholderTextColor={colors.muted} multiline
          style={{ flex: 1, minHeight: 46, maxHeight: 120, borderRadius: R.lg, borderWidth: 1, borderColor: colors.border, backgroundColor: colors.surfaceSecondary, paddingHorizontal: S.md, paddingVertical: S.sm, fontFamily: "Tajawal", fontSize: 16, color: colors.onSurface, textAlign: "right" }} />
        <Pressable testID="group-send" onPress={send} disabled={sending} style={{ width: 46, height: 46, borderRadius: 23, backgroundColor: colors.brandPrimary, alignItems: "center", justifyContent: "center", opacity: sending ? 0.6 : 1 }}>
          <Icon name="send" size={20} color={colors.onBrandPrimary} />
        </Pressable>
      </Row>
    </KeyboardAvoidingView>
  );
}
