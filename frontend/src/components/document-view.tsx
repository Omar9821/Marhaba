import { useEffect, useRef, useState } from "react";
import { Image, Platform, ScrollView, useWindowDimensions, View } from "react-native";

import { api } from "@/src/api";
import { useAuth } from "@/src/auth";
import { todayISO } from "@/src/format";
import { useTheme } from "@/src/theme";
import { Btn, EmptyState, ErrorView, Loading, Row, S, T } from "@/src/ui";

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

const ZOOMS = [1, 1.5, 2, 2.5, 3];

type Props = { doc: { id: string; version: number; pages: number }; footer?: React.ReactNode };

/** صفحات الوثيقة: تظهر الأولى فورًا وتلحقها البقية. `footer` لا يظهر إلا بعد اكتمال كل الصفحات. */
export function DocumentView(p: Props) {
  const [tick, setTick] = useState(0);
  return <Pages key={`${p.doc.id}:${p.doc.version}:${tick}`} {...p} onRetry={() => setTick((t) => t + 1)} />;
}

function Pages({ doc, footer, onRetry }: Props & { onRetry: () => void }) {
  const { user } = useAuth();
  const { colors } = useTheme();
  const win = useWindowDimensions();
  const hidden = useGuard();
  const across = useRef<any>(null);
  const [pages, setPages] = useState<{ src: string; ratio: number }[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [step, setStep] = useState(0);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {      // دون حفظ محلي: لا تبقى نسخة من الوثيقة على الجهاز
        for (let n = 1; n <= doc.pages && alive; n++) {
          const src = `data:image/jpeg;base64,${(await api.get(`/documents/${doc.id}/pages/${n}`)).data}`;
          const ratio = await new Promise<number>((res) => Image.getSize(src, (w, h) => res(h / w), () => res(1.414)));
          if (alive) setPages((p) => [...p, { src, ratio }]);
        }
      } catch (e: any) { if (alive) setErr(e?.message || "تعذر التحميل"); }
    })();
    return () => { alive = false; };
  }, [doc.id, doc.version, doc.pages]);

  const zoom = ZOOMS[step];
  const base = Math.min(win.width, 900);
  const width = base * zoom;
  const mark = `${user?.name ?? ""} · ${todayISO()}`;
  if (err) return <ErrorView message={err} onRetry={onRetry} />;
  if (!pages.length) return <Loading />;
  const sheets = pages.map((p, i) => (
    <View key={i} testID={`doc-page-${i + 1}`} ref={(n: any) => n?.classList?.add("doc-guard")} style={{ width, height: width * p.ratio, backgroundColor: "#fff", overflow: "hidden" }}>
      <Image source={{ uri: p.src }} style={{ width, height: width * p.ratio }} resizeMode="contain" />
      <View pointerEvents="none" style={{ position: "absolute", top: 0, bottom: 0, left: 0, right: 0, justifyContent: "space-around", alignItems: "center" }}>
        {[0, 1, 2].map((k) => <T key={k} style={{ color: "#12355B", opacity: 0.07, fontSize: 22 * zoom, transform: [{ rotate: "-25deg" }] }} numberOfLines={1}>{mark}</T>)}
      </View>
    </View>
  ));
  return (
    <View style={{ flex: 1 }}>
      <Row style={{ gap: S.sm, padding: S.sm, justifyContent: "center", alignItems: "center", backgroundColor: colors.surface, borderBottomWidth: 1, borderBottomColor: colors.border }}>
        <Btn testID="doc-zoom-in" small variant="secondary" icon="add" title="تكبير" disabled={step >= ZOOMS.length - 1} onPress={() => setStep((z) => Math.min(ZOOMS.length - 1, z + 1))} />
        <T variant="label" style={{ minWidth: 52, textAlign: "center" }}>{Math.round(zoom * 100)}%</T>
        <Btn testID="doc-zoom-out" small variant="outline" icon="remove" title="تصغير" disabled={step <= 0} onPress={() => setStep((z) => Math.max(0, z - 1))} />
      </Row>
      {hidden ? <EmptyState icon="eye-off-outline" title="أُخفيت الوثيقة" subtitle="عد إلى التطبيق أو اضغط على الصفحة لإظهارها" /> : null}
      <ScrollView style={{ flex: 1, display: hidden ? "none" : "flex" }} contentContainerStyle={{ alignItems: "center", paddingBottom: S.xl }}>
        {/* عند 100% لا يوجد تمرير أفقي: scrollEnabled={false} يعطّل اللمس كله على الويب فيمنع التنقل بين الصفحات */}
        {zoom === 1 ? <View style={{ width, gap: S.sm }}>{sheets}</View> : (
          <ScrollView ref={across} horizontal style={{ width: base, flexGrow: 0 }} contentContainerStyle={{ width, flexDirection: "column", gap: S.sm }}
            onContentSizeChange={() => across.current?.scrollToEnd({ animated: false })}>{sheets}</ScrollView>
        )}
        {pages.length < doc.pages ? <Loading label={`جاري تحميل الصفحة ${pages.length + 1} من ${doc.pages}…`} /> : footer ? <View style={{ width: base, padding: S.md }}>{footer}</View> : null}
      </ScrollView>
    </View>
  );
}
