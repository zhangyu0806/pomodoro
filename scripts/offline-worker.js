// The build plugin prepends the list of resources emitted for this version.
const scope = self.registration.scope;
const prefix = `pomodoro:${scope}:`;
const cacheName = prefix + build.version;
const absolute = (path) => new URL(path, scope).href;
const assets = new Map([...build.shell, ...build.optional].map((file) => [absolute(file), file]));
const reload = (file, signal) => new Request(absolute(file), { cache: "reload", integrity: build.integrity[file], signal });

async function cacheOptional(cache) {
  // Missing or stalled installation metadata and fonts must not block the timer.
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 2500);
  try {
    await Promise.allSettled(build.optional.map((file) => cache.add(reload(file, controller.signal))));
  } finally {
    clearTimeout(timeout);
  }
}

// A script served as plain text passes the byte integrity check but
// browsers refuse to execute it as a module.
function usableResponse(file, response) {
  if (!response?.ok) return false;
  const type = response.headers.get("Content-Type")?.split(";", 1)[0].trim().toLowerCase();
  if (file === "index.html") return type === "text/html";
  if (file.endsWith(".css")) return type === "text/css";
  if (!file.endsWith(".js")) return true;
  return /^(application|text)\/(x-)?(javascript|ecmascript)$/.test(type) ||
    /^text\/(javascript1\.[0-5]|jscript|livescript)$/.test(type);
}

async function install() {
  const cache = await caches.open(cacheName);
  await cache.addAll(build.shell.map((file) => reload(file)));
  if ((await inspectShell(cache)).missing.length) {
    // The cache name is specific to this build. Keep the active version.
    await caches.delete(cacheName);
    throw new TypeError("Unusable offline files");
  }
  await cacheOptional(cache);
}

const pendingShell = new Map();
let clearing;

async function openForRepair() {
  await clearing;
  return caches.open(cacheName);
}

function trackRepair(file, write) {
  if (!build.shell.includes(file)) return write;
  pendingShell.set(file, write);
  return write.finally(() => {
    if (pendingShell.get(file) === write) pendingShell.delete(file);
  });
}

async function matchesBuild(file, bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return "sha256-" + btoa(String.fromCharCode(...new Uint8Array(digest))) === build.integrity[file];
}

async function saveEntry(key, response, bytes) {
  // The server may already host a different version. Verify the exact response
  // we displayed instead of requesting index.html a second time.
  if (!await matchesBuild("index.html", bytes)) return;
  const cache = await openForRepair();
  await cache.put(key, response);
  return cache;
}

async function clearEmptyCache() {
  const cache = await caches.open(cacheName);
  if (!(await cache.keys()).length) await caches.delete(cacheName);
}

function repairEntry(key, response, bytes, empty) {
  // After eviction WebKit can retain an empty cache that drops writes.
  // Only repairs should wait for its removal. Never clear a cache just
  // because a lookup stalled or because only the stylesheet survived.
  if (empty && !clearing && !pendingShell.size) {
    clearing = clearEmptyCache().catch(() => {}).finally(() => { clearing = undefined; });
  }
  const write = saveEntry(key, response, bytes).catch(() => undefined);
  return trackRepair("index.html", write).then((cache) => {
    if (cache) return cacheOptional(cache);
  });
}

self.addEventListener("install", (event) => event.waitUntil(install()));

async function activate() {
  const keys = await caches.keys();
  await Promise.all(keys.filter((key) => key.startsWith(prefix) && key !== cacheName)
    .map((key) => caches.delete(key)));
  await self.clients.claim();
}

// Let existing tabs finish using their own version before clearing its assets.
self.addEventListener("activate", (event) => event.waitUntil(activate()));

// A stalled lookup can prevent even the page's retry link from loading.
function boundedRead(read, limit = 1000) {
  let timer;
  return Promise.race([
    read,
    new Promise((resolve) => { timer = setTimeout(() => resolve(null), limit); }),
  ]).finally(() => clearTimeout(timer));
}

// After one second try the network too. If it fails, a slow offline file
// has one more second to arrive. Reuse the lookup already in progress.
async function preferCache(lookup, download, pending) {
  const read = lookup();
  const cached = await boundedRead(read);
  if (cached?.response) return cached;
  const network = download(cached);
  // A navigation can miss a stylesheet that a previous page is still
  // saving. Race that repair against the network without delaying either.
  const fallback = cached === null ? read : pending?.then(lookup);
  if (!fallback) return network;

  const ready = (result) => result?.response?.ok ? result : Promise.reject();
  return Promise.any([network.then(ready), boundedRead(fallback).then(ready)]).catch(() => network);
}

async function readCache(key) {
  // Access itself may throw before the browser even returns a promise.
  try {
    const response = await caches.match(key, { cacheName });
    const file = assets.get(key);
    // A damaged cache can still have the right headers. Serving the same
    // broken entry on every retry would prevent even an online repair.
    if (response && build.shell.includes(file) &&
        !await matchesBuild(file, await response.clone().arrayBuffer())) return null;
    return response;
  } catch {
    return null;
  }
}

async function inspectShell(cache, files = build.shell) {
  const results = await Promise.all(files.map((file) =>
    cache ? cache.match(absolute(file)) : readCache(absolute(file))));
  return {
    missing: files.filter((file, index) => !usableResponse(file, results[index])),
    entry: results[files.indexOf("index.html")],
    empty: results.every((response) => response === undefined),
  };
}

self.addEventListener("message", (event) => {
  if (event.data !== "pomodoro:check-offline" || !event.ports[0]) return;
  const check = Promise.all(pendingShell.values())
    .then(() => inspectShell())
    .then(({ missing }) => !missing.length, () => false);
  event.waitUntil(boundedRead(check, 3000).then((ready) => event.ports[0].postMessage(ready === true)));
});

function recoveryPage(serverError = false) {
  // The browser may discard all cached files but retain the worker and local storage.
  const heading = serverError ? "服务暂时不可用" : "请联网重试";
  const message = serverError ? "请稍后重新加载，已保存的计时和统计会保留。"
    : "番茄钟的离线文件不完整。联网后重新加载，即可恢复浏览器中已保存的计时和统计。";
  return new Response(`<!doctype html><html lang="zh-CN">
    <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="color-scheme" content="light dark"><title>${heading} · 番茄钟</title>
    <style>main{max-width:34rem;margin:12vh auto;padding:0 1.5rem;font:1rem/1.6 system-ui}</style>
    <main><h1>${heading}</h1>
      <p>${message}</p>
      <a href="./">重新加载</a>
    </main></html>`, {
    status: 503,
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" },
  });
}

// A 200 placeholder can have closing tags but no script or visible content.
// Recognize only inert scaffolding. Leave scripts, redirects and unfamiliar
// markup alone so the current worker doesn't gate a new version on its layout.
function isEmptyShell(html) {
  const markup = html.replace(/<!--[^]*?-->/g, "");
  if (/<script\b|\bonload\s*=/i.test(markup)) return false;
  // Encoding and compatibility hints can't start the page. Preserve refresh
  // and unknown directives, even alongside a passive declaration.
  const passive = /\shttp-equiv\s*=\s*(["']?)(?:content-type|x-ua-compatible)\1(?=[\s/>])/i;
  for (const [tag] of markup.matchAll(/<meta\b(?:[^>"']|"[^"]*"|'[^']*')*>/gi)) {
    if (/\bhttp-equiv\b/i.test(tag.replace(passive, ""))) return false;
  }
  return !markup
    .replace(/<(head|title|noscript)\b[^>]*>[^]*?<\/\1\s*>/gi, "")
    .replace(/<!doctype\s+html\s*>|<\/?(?:html|body|div|main|span)\b[^>]*>/gi, "")
    .trim();
}

async function loadEntry(request) {
  // The page's loading hint cannot run before the server sends a document.
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(request, { signal: controller.signal });
    if (response.type === "opaqueredirect") return { response };
    if (response.status !== 200 || !usableResponse("index.html", response)) return { response: recoveryPage(true) };
    // Once a partial head is handed to the browser there may be no body to
    // display a retry link. Keep the small entry under the same time limit
    // through EOF, including when a server reports a truncated length as OK.
    const bytes = await response.clone().arrayBuffer();
    const html = new TextDecoder().decode(bytes);
    if (!/<\/(body|html)\s*>/i.test(html) || isEmptyShell(html)) return { response: recoveryPage(true) };
    return { response, bytes };
  } catch {
    return { response: recoveryPage(controller.signal.aborted) };
  } finally {
    clearTimeout(timeout);
  }
}

// The timer and backups remain accessible even when styles can't load.
const required = build.shell.filter((file) => !file.endsWith(".css"));
async function readEntry() {
  const { entry, missing, empty } = await inspectShell(null, required);
  return missing.length ? { missing, empty } : { response: entry };
}

async function navigate(request, key, previous, snapshot) {
  const { missing = [], empty } = snapshot ?? {};
  // The network may already serve a newer release than this worker.
  const { response, bytes } = await loadEntry(request);
  if (bytes && !response.redirected && (!snapshot || missing.includes("index.html"))) {
    return { response, repair: repairEntry(key, response.clone(), bytes, empty) };
  }
  // A second, now offline, navigation can arrive before the first one's
  // verified write finishes. Never delay a healthy network response or wait
  // for optional assets, and keep the retry page available if storage hangs.
  if (response.status === 503 && missing.length && missing.every((file) => previous.has(file))) {
    const repairs = Promise.all(missing.map((file) => previous.get(file))).then(readEntry);
    const recovered = await boundedRead(repairs, 2500).catch(() => undefined);
    if (recovered?.response) return recovered;
  }
  return { response };
}

async function serve(request, key, file) {
  if (request.mode === "navigate") return { response: await fetch(request) };
  // The integrity-checked script can start the timer while its copy is
  // still being written. Clone before the browser consumes the response.
  const response = await fetch(reload(file));
  // A mislabeled 200 must not win against a usable cached script.
  if (!usableResponse(file, response)) return { response: response.ok ? Response.error() : response };
  const copy = response.clone();
  const write = openForRepair().then((cache) => cache.put(key, copy)).catch(() => {});
  return { response, repair: trackRepair(file, write) };
}

function respond(event, result) {
  event.respondWith(result.then(({ response }) => response));
  event.waitUntil(result.then(({ repair }) => repair).catch(() => {}));
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (request.mode === "navigate") {
    url.search = "";
    url.hash = "";
    if (url.href === scope) url.pathname += "index.html";
    if (url.href === absolute("index.html")) {
      const previous = new Map(pendingShell);
      respond(event, preferCache(readEntry, (snapshot) => navigate(request, url.href, previous, snapshot)));
      return;
    }
  }
  const file = assets.get(url.href);
  if (!file) return;
  const pending = pendingShell.get(file);
  const lookup = () => readCache(url.href).then((response) =>
    usableResponse(file, response) ? { response } : undefined);
  respond(event, preferCache(lookup, () => serve(request, url.href, file), pending));
});
