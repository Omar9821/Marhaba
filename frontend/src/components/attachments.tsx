import { useEffect, useState } from "react";
import { Image, Pressable, View } from "react-native";

import { api } from "@/src/api";
import { PickedFile, pickFiles, saveFile } from "@/src/files";
import { useTheme } from "@/src/theme";
import { FileMeta } from "@/src/types";
import { Btn, Icon, R, Row, S, T, useToast } from "@/src/ui";

const MAX_FILES = 5;

/** ملفات مختارة قبل الإرسال: مشتركة بين المحادثات والمجموعات والنماذج. */
export function useAttachments() {
  const toast = useToast();
  const [files, setFiles] = useState<PickedFile[]>([]);
  const [busy, setBusy] = useState(false);
  const pick = async () => {
    setBusy(true);
    try {
      const add = await pickFiles();
      if (files.length + add.length > MAX_FILES) toast(`الحد الأقصى ${MAX_FILES} ملفات`, "error");
      setFiles((f) => [...f, ...add].slice(0, MAX_FILES));
    } catch (e: any) { toast(e?.message || "تعذر اختيار الملف", "error"); } finally { setBusy(false); }
  };
  return { files, busy, pick, remove: (i: number) => setFiles((x) => x.filter((_, j) => j !== i)), clear: () => setFiles([]), payload: files.map(({ name, type, data }) => ({ name, type, data })) };
}
type Att = ReturnType<typeof useAttachments>;

function Chips({ att }: { att: Att }) {
  const { colors } = useTheme();
  return (
    <>
      {att.files.map((f, i) => (
        <Pressable key={i} testID={`att-${i}`} accessibilityLabel={`إزالة ${f.name}`} onPress={() => att.remove(i)} style={{ flexDirection: "row", gap: S.xs, alignItems: "center", maxWidth: "100%", borderWidth: 1, borderColor: colors.border, borderRadius: R.md, paddingHorizontal: S.sm, paddingVertical: 4 }}>
          {f.type.startsWith("image/") ? <Image source={{ uri: `data:${f.type};base64,${f.data}` }} style={{ width: 32, height: 32, borderRadius: 4 }} /> : <Icon name="document-attach-outline" size={16} color={colors.brandPrimary} />}
          <T variant="caption" numberOfLines={1} style={{ flexShrink: 1 }}>{f.name}</T><Icon name="close" size={14} color={colors.muted} />
        </Pressable>
      ))}
    </>
  );
}

/** شريط الملفات المختارة فوق حقل كتابة الرسالة. */
export function PendingFiles({ att }: { att: Att }) {
  const { colors } = useTheme();
  if (!att.files.length) return null;
  return <Row style={{ gap: S.sm, paddingHorizontal: S.md, paddingTop: S.sm, flexWrap: "wrap", backgroundColor: colors.surface }}><Chips att={att} /></Row>;
}

export function AttachButton({ att, testID }: { att: Att; testID?: string }) {
  const { colors } = useTheme();
  return (
    <Pressable testID={testID} accessibilityLabel="إرفاق ملف" onPress={att.pick} disabled={att.busy} style={{ width: 46, height: 46, borderRadius: 23, borderWidth: 1, borderColor: colors.border, alignItems: "center", justifyContent: "center", opacity: att.busy ? 0.5 : 1 }}>
      <Icon name="attach" size={22} color={colors.brandPrimary} />
    </Pressable>
  );
}

/** حقل المرفقات داخل النماذج. */
export function AttachField({ att, hint, testID }: { att: Att; hint?: string; testID?: string }) {
  return (
    <View style={{ gap: S.sm }}>
      <Btn testID={testID} small variant="outline" icon="attach" title="إرفاق صورة أو مستند" onPress={att.pick} loading={att.busy} />
      <T variant="caption">{hint ?? `اختياري: حتى ${MAX_FILES} ملفات، 5 ميغابايت لكل ملف`}</T>
      {att.files.length ? <Row style={{ gap: S.sm, flexWrap: "wrap" }}><Chips att={att} /></Row> : null}
    </View>
  );
}

/** مرفق مستلم: الصورة تظهر مباشرة، وغيرها يُنزَّل بالضغط. */
export function FileChip({ path, f, mine }: { path: string; f: FileMeta; mine?: boolean }) {
  const { colors } = useTheme();
  const toast = useToast();
  const [src, setSrc] = useState<string | null>(null);
  const isImg = f.type.startsWith("image/");
  useEffect(() => { if (isImg) api.get(path).then((r) => setSrc(`data:${r.type};base64,${r.data}`)).catch(() => {}); }, [path, isImg]);
  const open = async () => {
    try { const r = await api.get(path); saveFile(r.name, r.type, r.data); } catch (e: any) { toast(e?.message || "تعذر فتح الملف", "error"); }
  };
  if (isImg && src) return <Pressable testID={`file-${f.id}`} onPress={open}><Image source={{ uri: src }} style={{ width: 200, height: 150, borderRadius: R.md }} resizeMode="cover" /></Pressable>;
  return (
    <Pressable testID={`file-${f.id}`} onPress={open} style={{ flexDirection: "row", alignItems: "center", gap: S.xs }}>
      <Icon name="document-attach-outline" size={18} color={mine ? colors.onBrandPrimary : colors.brandPrimary} />
      <T style={{ color: mine ? colors.onBrandPrimary : colors.onSurface, textDecorationLine: "underline", flexShrink: 1 }} numberOfLines={1}>{f.name} ({Math.max(1, Math.round(f.size / 1024))} ك.ب)</T>
    </Pressable>
  );
}
