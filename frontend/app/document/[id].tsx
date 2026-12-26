import { useLocalSearchParams } from "expo-router";
import { useEffect, useState } from "react";
import { Image, Platform, ScrollView, useWindowDimensions, View } from "react-native";

import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { stamp, todayISO } from "@/src/format";
import { useTheme } from "@/src/theme";
import { MyDocument } from "@/src/types";
import { Btn, Card, EmptyState, ErrorView, Header, Loading, Row, S, T, useToast } from "@/src/ui";

/** يمنع الطباعة والنسخ والحفظ بالضغط المطوّل، ويخفي الوثيقة حين تفقد الصفحة التركيز. لا يستطيع أي موقع منع لقطة الشاشة منعًا تامًا. */
function useGuard() {
  const [hidden, setHidden] = useState(false);
  useEffect(() => {
    if (Platform.OS !== "web") return;
    const css = document.createElement("style");
    css.textContent = "@media print{body{display:none!important}} .doc-guard,.doc-guard *{-webkit-touch-callout:none!important;-webkit-user-select:none!important;user-select:none!important} .doc-guard img{pointer-events:none!important}";
    document.head.appendChild(css);
    const off = () => setHidden(true), on = () => setHidden(false);
    const vis = () => setHidden(document.hidden);
    const stop = (e: Event) => { if ((e.target as HTMLElement)?.closest?.(".doc-guard")) e.preventDefault(); };
    window.addEventListener("blur", off); window.addEventListener("focus", on);
    document.addEventListener("visibilitychange", vis);
    ["contextmenu", "dragstart", "copy"].forEach((k) => document.addEventListener(k, stop));
    return () => {
      css.remove(); window.removeEventListener("blur", off); window.removeEventListener("focus", on);
      document.removeEventListener("visibilitychange", vis);
      ["contextmenu", "dragstart", "copy"].forEach((k) => document.removeEventListener(k, stop));
    };
  }, []);
  return hidden;
}

export default function DocumentScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const { user } = useAuth();
  const { colors } = useTheme();
  const toast = useToast();
  const win = useWindowDimensions();
  const hidden = useGuard();
  const [doc, setDoc] = useState<MyDocument | null>(null);
  const [pages, setPages] = useState<{ src: string; ratio: number }[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [zoom, setZoom] = useState(1);
  const [busy, setBusy] = useState(false);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let alive = true;
    (async () => {
      setErr(null);
      try {      // دون حفظ محلي: لا تبقى نسخة من الوثيقة على الجهاز
        const d = ((await api.get("/me/documents")) as MyDocument[]).find((x) => x.id === id);
        if (!d) throw new Error("الوثيقة غير متاحة لمنصبك");
        const out: { src: string; ratio: number }[] = [];
        for (let n = 1; n <= d.pages; n++) {
          const src = `data:image/jpeg;base64,${(await api.get(`/documents/${id}/pages/${n}`)).data}`;
          const ratio = await new Promise<number>((res) => Image.getSize(src, (w, h) => res(h / w), () => res(1.414)));
          out.push({ src, ratio });
        }
        if (alive) { setPages(out); setDoc(d); }
      } catch (e: any) { if (alive) setErr(e?.message || "تعذر التحميل"); }
    })();
    return () => { alive = false; };
  }, [id, tick]);

  const ack = async () => {
    if (!doc) return;
    setBusy(true);
    try { const r = await api.post(`/documents/${id}/ack`, { version: doc.version }); setDoc({ ...doc, ack_at: r.ack_at }); toast("سُجِّل اطلاعك"); }
    catch (e: any) { toast(e?.message || "تعذر التسجيل", "error"); if (e?.status === 409) setTick((t) => t + 1); }
    finally { setBusy(false); }
  };

  const base = Math.min(win.width, 900) - S.md * 2;
  const width = base * zoom;
  const mark = `${user?.name ?? ""} · ${todayISO()}`;
  return (
    <View style={{ flex: 1, backgroundColor: colors.surfaceSecondary }}>
      <Header back title={doc?.title ?? "وثيقة"} subtitle="للاطلاع فقط — تحمل اسمك" />
      {err ? <ErrorView message={err} onRetry={() => setTick((t) => t + 1)} /> : !doc ? <Loading /> : hidden ? <EmptyState icon="eye-off-outline" title="أُخفيت الوثيقة" subtitle="عد إلى التطبيق أو اضغط على الصفحة لإظهارها" /> : (
        <ScrollView contentContainerStyle={{ padding: S.md, gap: S.md, alignItems: "center" }}>
          <Row style={{ gap: S.sm }}>
            <Btn testID="doc-zoom-in" small variant="outline" icon="add" title="تكبير" disabled={zoom >= 2.5} onPress={() => setZoom((z) => Math.min(2.5, z + 0.5))} />
            <Btn testID="doc-zoom-out" small variant="outline" icon="remove" title="تصغير" disabled={zoom <= 1} onPress={() => setZoom((z) => Math.max(1, z - 0.5))} />
          </Row>
          {pages.map((p, i) => (
            <ScrollView key={i} horizontal style={{ width: base, flexGrow: 0 }} contentContainerStyle={{ width }}>
              <View testID={`doc-page-${i + 1}`} {...({ className: "doc-guard", dataSet: { guard: "1" } } as any)} ref={(n: any) => n?.classList?.add("doc-guard")} style={{ width, height: width * p.ratio, backgroundColor: "#fff", overflow: "hidden" }}>
                <Image source={{ uri: p.src }} style={{ width, height: width * p.ratio }} resizeMode="contain" />
                <View pointerEvents="none" style={{ position: "absolute", top: 0, bottom: 0, left: 0, right: 0, justifyContent: "space-around", alignItems: "center" }}>
                  {[0, 1, 2, 3, 4].map((k) => <T key={k} style={{ color: "#12355B", opacity: 0.13, fontSize: 24 * zoom, transform: [{ rotate: "-25deg" }] }} numberOfLines={1}>{mark}</T>)}
                </View>
              </View>
            </ScrollView>
          ))}
          <Card style={{ gap: S.sm, width: base }}>
            {doc.ack_at ? <T testID="doc-acked" variant="label" color="success">اطلعت على هذه الوثيقة: {stamp(doc.ack_at)}</T> : (
              <>
                <T variant="caption">بالضغط على الزر أؤكد أنني قرأت هذه الوثيقة. يُسجَّل اسمك والتاريخ والساعة.</T>
                <Btn testID="doc-ack" title="اطلعت عليها" icon="checkmark-circle-outline" onPress={ack} loading={busy} />
              </>
            )}
          </Card>
        </ScrollView>
      )}
    </View>
  );
}
