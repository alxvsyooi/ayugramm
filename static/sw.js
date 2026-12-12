self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (e) {
    data = { title: "Новое сообщение", body: event.data ? event.data.text() : "" };
  }
  event.waitUntil(
    self.registration.showNotification(data.title || "Новое сообщение", {
      body: data.body || "",
      tag: data.tag,
      renotify: Boolean(data.tag),
      data: { url: data.url },
      icon: "/static/icon-192.png",
      badge: "/static/icon-192.png",
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  // iOS web apps can't open a tg:// link straight from the service worker,
  // so open a page that redirects to it, which hands off to AyuGram.
  const url = event.notification.data && event.notification.data.url;
  const target = url ? "/open#" + encodeURIComponent(url) : "/";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(async (clients) => {
      for (const client of clients) {
        if ("navigate" in client) {
          const navigated = await client.navigate(target).catch(() => null);
          if (navigated) return navigated.focus();
        }
      }
      return self.clients.openWindow(target);
    })
  );
});
