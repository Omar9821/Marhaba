// خدمة الإشعارات (Web Push): تعرض الإشعار حتى والتطبيق مغلق، وتفتح الصفحة المعنيّة عند النقر.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("push", (event) => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch (e) { d = { title: "مسار الأداء", body: event.data ? event.data.text() : "" }; }
  event.waitUntil((async () => {
    await self.registration.showNotification(d.title || "مسار الأداء", {
      body: d.body || "", icon: "/icon-192.png", badge: "/icon-192.png", dir: "rtl", lang: "ar", data: { url: d.url || "/" },
    });
    // الرقم الصغير على أيقونة التطبيق (عدد غير المقروء) عند تثبيت الاختصار
    try { if (d.badge && self.navigator && self.navigator.setAppBadge) await self.navigator.setAppBadge(d.badge); } catch (e) {}
  })());
});
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/";
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const c of all) {
      if ("focus" in c) { await c.focus(); if ("navigate" in c) { try { await c.navigate(url); } catch (e) {} } return; }
    }
    await self.clients.openWindow(url);
  })());
});

// الصفحة الرئيسية تُجلب من الشبكة دائمًا حتى تصل التحديثات الجديدة لكل الأجهزة (لا نسخة قديمة مخزّنة).
self.addEventListener("fetch", (event) => {
  if (event.request.mode === "navigate") {
    event.respondWith(fetch(event.request, { cache: "no-store" }).catch(() => fetch(event.request)));
  }
});
