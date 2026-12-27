// The build plugin prepends the list of resources emitted for this version.
const scope = self.registration.scope;
const prefix = `pomodoro:${scope}:`;
const cacheName = prefix + build.version;
const absolute = (path) => new URL(path, scope).href;
const assets = new Set([...build.shell, ...build.fonts].map(absolute));

async function install() {
  const cache = await caches.open(cacheName);
  const reload = (file) => new Request(absolute(file), { cache: "reload", integrity: build.integrity[file] });
  await cache.addAll(build.shell.map(reload));
  // A missing optional font should not make the timer unavailable offline.
  await Promise.allSettled(build.fonts.map((file) => cache.add(reload(file))));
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

async function serve(request, key) {
  try {
    const cached = await caches.match(key, { cacheName });
    if (cached) return cached;
    // The browser can evict the cache without uninstalling the worker.
    if (request.mode === "navigate") {
      await install();
      const restored = await caches.match(key, { cacheName });
      if (restored) return restored;
    }
  } catch {
    // A local storage failure must not break an online visit.
  }
  return fetch(request);
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (request.mode === "navigate") {
    url.search = "";
    url.hash = "";
    if (url.href === scope) url.pathname += "index.html";
  }
  if (!assets.has(url.href)) return;
  event.respondWith(serve(request, url.href));
});
