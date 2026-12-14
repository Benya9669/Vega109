"use strict";
// The allowlist deliberately excludes API responses, streams and artwork.
const cacheName = "vega-shell-1.0.0-rc18-modules";
const assets = ["/", "/app.js", "/styles.css", "/manifest.webmanifest",
  "/fonts/arimo-400.ttf", "/fonts/arimo-700.ttf", "/fonts/gelasio-700.ttf",
  "/icon.svg", "/icon-192.png", "/icon-512.png"];
self.addEventListener("install", event => event.waitUntil((async () => {
  const cache = await caches.open(cacheName);
  await cache.addAll(assets.map(path => new Request(path, {cache:"reload", credentials:"omit"})));
  await self.skipWaiting();
})()));
self.addEventListener("activate", event => event.waitUntil((async () => {
  for (const key of await caches.keys()) {
    if (key.startsWith("vega-shell-") && key !== cacheName) await caches.delete(key);
  }
  await self.clients.claim();
})()));
self.addEventListener("fetch", event => {
  const req = event.request, url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin ||
      url.search || !assets.includes(url.pathname)) return;
  event.respondWith(fetch(req).catch(async () =>
    (await caches.open(cacheName)).match(url.pathname)));
});
