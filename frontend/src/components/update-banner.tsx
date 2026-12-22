import { useEffect, useState } from "react";
import { Platform, Pressable } from "react-native";

import { useTheme } from "@/src/theme";
import { T } from "@/src/ui";

const entryOf = (html: string) => (html.match(/\/_expo\/static\/js\/web\/entry-[a-f0-9]+\.js/) || [])[0] ?? null;

/** يفحص هل نُشر إصدار أحدث من التطبيق ويعرض شريط «تحديث متاح» بزر إعادة التحميل (للويب والاختصار المثبّت). */
export function UpdateBanner() {
  const { colors } = useTheme();
  const [stale, setStale] = useState(false);
  useEffect(() => {
    if (Platform.OS !== "web" || typeof document === "undefined") return;
    const mine = entryOf(document.documentElement.outerHTML);
    if (!mine) return;
    const check = async () => {
      try {
        const r = await fetch("/", { cache: "no-store" });
        const theirs = entryOf(await r.text());
        if (theirs && theirs !== mine) setStale(true);
      } catch {}
    };
    check();
    const t = setInterval(check, 5 * 60 * 1000);
    const vis = () => { if (document.visibilityState === "visible") check(); };
    document.addEventListener("visibilitychange", vis);
    return () => { clearInterval(t); document.removeEventListener("visibilitychange", vis); };
  }, []);
  if (!stale) return null;
  return (
    <Pressable testID="update-banner" onPress={() => (window as any).location.reload()}
      style={{ position: "absolute", top: 0, left: 0, right: 0, zIndex: 50, backgroundColor: colors.accent, paddingVertical: 10, paddingHorizontal: 16 }}>
      <T variant="label" style={{ color: "#ffffff", textAlign: "center" }}>يتوفر إصدار جديد من التطبيق — اضغط هنا للتحديث</T>
    </Pressable>
  );
}
