// Offline support: the app shell and libraries are cached; data is fetched fresh when
// possible and falls back to the last copy (the page shows how old the data is).
const SHELL = "shell-v4";
const DATA = "data-v1";
const FILES = [
  "./", "index.html", "style.css", "app.js", "manifest.webmanifest", "icon-192.png",
  "https://unpkg.com/maplibre-gl@5.24.1/dist/maplibre-gl.css",
  "https://unpkg.com/maplibre-gl@5.24.1/dist/maplibre-gl.js",
  "https://unpkg.com/deck.gl@9.4.1/dist.min.js",
];
self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => ![SHELL, DATA].includes(k)).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});
// GRAP alerts (Stage 6): show the push, open the GRAP card when tapped.
self.addEventListener("push", (e) => {
  let m = {};
  try { m = e.data ? e.data.json() : {}; } catch { m = { body: e.data?.text() }; }
  e.waitUntil(self.registration.showNotification(m.title || "GRAP update (unofficial)", {
    body: m.body || "", icon: "icon-192.png", badge: "icon-192.png",
    tag: "grap", renotify: true, data: { url: m.url || "./#grap" },
  }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || "./#grap", self.registration.scope).href;
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((cs) => {
    const c = cs.find((x) => x.url.startsWith(self.registration.scope));
    return c ? c.navigate(url).then((w) => (w || c).focus()) : self.clients.openWindow(url);
  }));
});
self.addEventListener("fetch", (e) => {
  if (e.request.method !== "GET") return;
  const url = new URL(e.request.url);
  const isData = url.pathname.startsWith("/api/") || url.pathname.includes("/font/");
  if (isData) {
    e.respondWith(
      fetch(e.request)
        .then((r) => {
          const copy = r.clone();
          if (r.ok) caches.open(DATA).then((c) => c.put(e.request, copy));
          return r;
        })
        .catch(() => caches.match(e.request)),
    );
  } else {
    e.respondWith(
      fetch(e.request)
        .then((r) => {
          const copy = r.clone();
          if (r.ok) caches.open(SHELL).then((c) => c.put(e.request, copy));
          return r;
        })
        .catch(() => caches.match(e.request)),
    );
  }
});
