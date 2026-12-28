/** إشعار داخلي: تغيّر سجل الاطلاع، فتُحدَّث البطاقات المعروضة خلف شاشة الوثائق الإلزامية. */
const listeners = new Set<() => void>();
export const docsChanged = () => listeners.forEach((f) => f());
export function onDocsChanged(f: () => void) {
  listeners.add(f);
  return () => { listeners.delete(f); };
}
