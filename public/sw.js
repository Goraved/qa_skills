/* Lets the installed site open without a network. Pages always come from the network when there is one, so the figures
   are never older than they would be in a browser; the kept copy is only for when the network fails. */
const PAGES = "pages-1", FILES = "files-1";
const OFFLINE = `<!DOCTYPE html><html lang="uk"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Немає мережі · QA SKILLS</title><style>:root{color-scheme:light dark}body{font:1.1rem/1.5 system-ui;margin:20vh auto;max-width:28rem;padding:0 1.5rem}</style>
<h1>Немає мережі</h1><p>Цю сторінку ще не збережено на пристрої. Сторінки, які ви вже відкривали, доступні й без мережі.</p>
<p><a href="/">На головну</a> · <a href="">Спробувати ще раз</a></p></html>`;

const keep = async (name, request, response, most) => {
  const cache = await caches.open(name);
  await cache.delete(request); /* put back at the end: the first keys are the ones to drop */
  await cache.put(request, response);
  const keys = await cache.keys();
  await Promise.all(keys.slice(0, Math.max(0, keys.length - most)).map((k) => cache.delete(k)));
};

addEventListener("install", (e) => {
  skipWaiting();
  e.waitUntil((async () => {
    const res = await fetch("/");
    if (!res.ok) return;
    const text = await res.clone().text();
    const files = [...text.matchAll(/(?:href|src)="(\/static\/[^"]+\.(?:css|js|woff2)[^"]*)"/g)].map((m) => m[1]);
    await keep(PAGES, "/", res, 60);
    await (await caches.open(FILES)).addAll([...new Set(files)]);
  })().catch(() => {})); /* no network now: the pages are kept as they are opened */
});

addEventListener("activate", (e) => e.waitUntil((async () => {
  const old = (await caches.keys()).filter((k) => k !== PAGES && k !== FILES);
  await Promise.all(old.map((k) => caches.delete(k)));
  await clients.claim();
})()));

addEventListener("fetch", (e) => {
  const { request } = e, url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== location.origin) return;
  /* these never change under the same address */
  if (url.pathname.startsWith("/static/") && (url.searchParams.has("v") || url.pathname.endsWith(".woff2"))) {
    e.respondWith((async () => {
      const kept = await caches.match(request);
      if (kept) return kept;
      const res = await fetch(request);
      if (res.ok) e.waitUntil(keep(FILES, request, res.clone(), 20));
      return res;
    })());
    return;
  }
  if (!(request.headers.get("Accept") || "").includes("text/html")) return;
  e.respondWith((async () => {
    try {
      const res = await fetch(request);
      /* downloads are not pages */
      if (res.ok && (res.headers.get("Content-Type") || "").startsWith("text/html")) {
        e.waitUntil(keep(PAGES, url.href, res.clone(), 60));
      }
      return res;
    } catch (error) {
      const kept = await caches.match(url.href);
      if (kept) return kept;
      if (request.mode !== "navigate") throw error;
      return new Response(OFFLINE, { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } });
    }
  })());
});
