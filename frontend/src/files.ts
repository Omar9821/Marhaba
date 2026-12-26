import * as DocumentPicker from "expo-document-picker";
import { Platform } from "react-native";

export type PickedFile = { name: string; type: string; data: string; size: number };
const MAX = 5 * 1024 * 1024;

/** يصغّر الصور على الويب (صور الهاتف غالبًا أكبر من الحد) وينزع منها بيانات الموقع والجهاز. عند التعذر تُرسل كما هي. */
async function shrink(blob: Blob, name: string): Promise<{ blob: Blob; name: string }> {
  if (Platform.OS !== "web" || !blob.type.startsWith("image/") || blob.type === "image/gif") return { blob, name };
  try {
    const bmp = await createImageBitmap(blob, { imageOrientation: "from-image" });
    const k = Math.min(1, 1920 / Math.max(bmp.width, bmp.height));
    const c = document.createElement("canvas");
    c.width = Math.max(1, Math.round(bmp.width * k)); c.height = Math.max(1, Math.round(bmp.height * k));
    const g = c.getContext("2d")!;
    g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height);
    g.drawImage(bmp, 0, 0, c.width, c.height);
    const out = await new Promise<Blob | null>((res) => c.toBlob(res, "image/jpeg", 0.82));
    if (!out || (blob.type !== "image/jpeg" && out.size >= blob.size)) return { blob, name };
    return { blob: out, name: name.replace(/\.[^.]+$/, "") + ".jpg" };
  } catch { return { blob, name }; }
}

/** يختار ملفات (صور/مستندات) ويعيدها base64 — يعمل على الويب والجوال. */
export async function pickFiles(): Promise<PickedFile[]> {
  const r = await DocumentPicker.getDocumentAsync({ multiple: true, copyToCacheDirectory: true, type: ["image/*", "application/pdf", "application/*", "text/*"] });
  if (r.canceled) return [];
  const out: PickedFile[] = [];
  for (const a of r.assets) {
    const raw = await (await fetch(a.uri)).blob();
    const { blob, name } = await shrink(raw.type || !a.mimeType ? raw : raw.slice(0, raw.size, a.mimeType), a.name);
    if (blob.size > MAX) throw new Error(`الملف ${a.name} أكبر من 5 ميغابايت`);
    const data = await new Promise<string>((res, rej) => {
      const fr = new FileReader();
      fr.onload = () => res(String(fr.result).split(",")[1] || "");
      fr.onerror = rej;
      fr.readAsDataURL(blob);
    });
    out.push({ name, type: blob.type || a.mimeType || "application/octet-stream", data, size: blob.size });
  }
  return out;
}

/** يفتح/ينزّل ملفًا مستلمًا (base64) على الويب. */
export function saveFile(name: string, type: string, b64: string) {
  if (Platform.OS !== "web") return;
  const bin = atob(b64);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  const url = URL.createObjectURL(new Blob([arr], { type }));
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
