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

function trackRepair(file, write) {
  if (!build.shell.includes(file)) return write;
  pendingShell.set(file, write);
  return write.finally(() => {
    if (pendingShell.get(file) === write) pendingShell.delete(file);
  });
}

async function saveEntry(key, response, bytes) {
  // The server may already host a different version. Verify the exact response
  // we displayed instead of requesting index.html a second time.
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  const integrity = "sha256-" + btoa(String.fromCharCode(...new Uint8Array(digest)));
  if (integrity !== build.integrity["index.html"]) return;
  const cache = await caches.open(cacheName);
  await cache.put(key, response);
  return cache;
}

function repairEntry(key, response, bytes) {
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

async function inspectShell(cache) {
  const store = cache ?? await caches.open(cacheName);
  const files = await Promise.all(build.shell.map((file) => store.match(absolute(file))));
  return {
    missing: build.shell.filter((file, index) => !usableResponse(file, files[index])),
    entry: files[build.shell.indexOf("index.html")],
  };
}

self.addEventListener("message", (event) => {
  if (event.data !== "pomodoro:check-offline" || !event.ports[0]) return;
  event.waitUntil(Promise.all(pendingShell.values())
    .then(() => inspectShell())
    .then(({ missing }) => !missing.length, () => false)
    .then((ready) => event.ports[0].postMessage(ready)));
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
    if (!/<\/(body|html)\s*>/i.test(html)) return { response: recoveryPage(true) };
    return { response, bytes };
  } catch {
    return { response: recoveryPage(controller.signal.aborted) };
  } finally {
    clearTimeout(timeout);
  }
}

function cachedEntry(shell) {
  // A missing stylesheet still allows access to the timer and local backups.
  if (shell?.missing.every((file) => file.endsWith(".css"))) return shell.entry;
}

async function navigate(request, key) {
  const previous = new Map(pendingShell);
  const shell = await inspectShell().catch(() => null);
  const missing = shell?.missing;
  const cached = cachedEntry(shell);
  if (cached) return { response: cached };
  // The network may already serve a newer release than this worker.
  const { response, bytes } = await loadEntry(request);
  if (bytes && !response.redirected && missing?.includes("index.html")) {
    // After idle eviction WebKit can retain a cache that accepts writes but stays empty.
    if (missing.length === build.shell.length) await caches.delete(cacheName).catch(() => {});
    return { response, repair: repairEntry(key, response.clone(), bytes) };
  }
  // A second, now offline, navigation can arrive before the first one's
  // verified write finishes. Never delay a healthy network response or wait
  // for optional assets, and keep the retry page available if storage hangs.
  const required = missing?.filter((file) => !file.endsWith(".css"));
  if (response.status === 503 && required?.length && required.every((file) => previous.has(file))) {
    let timeout;
    const recovered = await Promise.race([
      Promise.all(required.map((file) => previous.get(file))).then(() => inspectShell())
        .then(cachedEntry).catch(() => undefined),
      new Promise((resolve) => { timeout = setTimeout(resolve, 2500); }),
    ]);
    clearTimeout(timeout);
    if (recovered) return { response: recovered };
  }
  return { response };
}

async function serve(request, key) {
  const cached = await caches.match(key, { cacheName }).catch(() => undefined);
  const file = assets.get(key);
  if (file && usableResponse(file, cached)) return { response: cached };
  if (!file || request.mode === "navigate") return { response: await fetch(request) };
  // The integrity-checked script can start the timer while its copy is
  // still being written. Clone before the browser consumes the response.
  const response = await fetch(reload(file));
  if (!usableResponse(file, response)) return { response };
  const copy = response.clone();
  const write = caches.open(cacheName).then((cache) => cache.put(key, copy)).catch(() => {});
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
      respond(event, navigate(request, url.href));
      return;
    }
  }
  if (!assets.has(url.href)) return;
  respond(event, serve(request, url.href));
});
