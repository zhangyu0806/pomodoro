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
  // An interrupted first install can leave WebKit with an empty cache
  // that ignores writes on the next attempt.
  if (!self.registration.active) await clearEmptyCache();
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
const backupWrites = new WeakSet();
const pendingEntries = new WeakMap();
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
    // The online repair can also replace a damaged or missing offline copy,
    // even if this build was the only one ever installed.
    if (!pendingShell.size) return checkActivation();
  });
}

async function matchesBuild(file, bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return "sha256-" + btoa(String.fromCharCode(...new Uint8Array(digest))) === build.integrity[file];
}

async function saveEntry(key, response) {
  const cache = await openForRepair();
  await cache.put(key, response);
  return cache;
}

async function clearEmptyCache() {
  if (!await caches.has(cacheName)) return;
  const cache = await caches.open(cacheName);
  if (!(await cache.keys()).length) return caches.delete(cacheName);
}

function repairEntry(key, response, bytes, empty, backup) {
  // A second navigation may display unrelated HTML. It must not replace
  // the pending write that another offline tab is still waiting for.
  if (!empty && pendingShell.has("index.html")) return;
  // A newer page or maintenance response must leave even an empty cache
  // name intact. The name is what permits a later offline restoration.
  const verified = matchesBuild("index.html", bytes);
  // After eviction WebKit can retain an empty cache that drops writes.
  // Only repairs should wait for its removal. Never clear a cache just
  // because a lookup stalled or because only the stylesheet survived.
  let spare;
  if (empty && !clearing && !pendingShell.size) {
    clearing = verified.then((matches) => matches && clearEmptyCache())
      .catch(() => {}).finally(() => { clearing = undefined; });
    spare = clearing.then((removed) => removed && backup);
  }
  const write = verified.then((matches) => matches ? saveEntry(key, response) : undefined).catch(() => undefined);
  const repairs = [trackRepair("index.html", write)];
  if (spare) {
    // A healthy entry can arrive while its scripts are still unavailable.
    // Only fill an actually empty cache after verifying this exact
    // build. Asset requests can race these writes against a healthy server.
    build.shell.forEach((file, index) => {
      if (file === "index.html") return;
      const restore = Promise.all([write, spare]).then(([cache, copy]) => {
        if (cache && copy) return cache.put(absolute(file), copy[index]);
      }).catch(() => {});
      backupWrites.add(restore);
      repairs.push(trackRepair(file, restore));
    });
  }
  return Promise.all(repairs).then(([cache]) => {
    if (cache) return cacheOptional(cache);
  });
}

self.addEventListener("install", (event) => event.waitUntil(install()));

// WebKit can lose every entry on worker restart while retaining the cache
// name. Keep a single copy of the active shell, never any user records.
function shellRecord(value, canWrite) {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(prefix + "offline", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("shell");
    request.onblocked = request.onerror = reject;
    request.onsuccess = () => {
      const db = request.result;
      try {
        if (canWrite && !canWrite()) return resolve();
        const tx = db.transaction("shell", value ? "readwrite" : "readonly");
        const store = tx.objectStore("shell");
        const operation = value ? store.put(value, "active") : store.get("active");
        tx.oncomplete = () => resolve(operation.result);
        tx.onabort = reject;
      } catch (error) {
        reject(error);
      } finally {
        db.close();
      }
    };
  });
}

function shellHeaders(headers) {
  return [...headers].filter(([key]) =>
    /^(content-type|content-security-policy|cross-origin-.*-policy|permissions-policy|referrer-policy|x-frame-options)$/i.test(key));
}

// After a long wait Firefox can serve a new build without running its
// activation handler. Check for leftover versions on the first cold visit.
let checkedActivation = false;
let previousVersions = [];
let copyRevision = 0;
let writingCopy;
function checkActivation(activating = false) {
  return boundedRead(finishActivation(activating), activating ? 500 : 2500).catch(() => {});
}

async function finishActivation(activating) {
  const worker = self.registration.active;
  // A navigation may have saved a verified copy while activation was
  // waiting for its database connection. Drop the late write as well.
  const revision = copyRevision;
  const current = () => revision === copyRevision &&
    (activating ? worker?.state !== "redundant" : worker?.state === "activated") &&
    !self.registration.waiting && !self.registration.installing;
  if (!current()) return;
  const keys = await caches.keys();
  const previous = keys.filter(key => key.startsWith(prefix) && key !== cacheName);
  if (!keys.includes(cacheName) || !current()) return;
  previousVersions = previous;
  if (!activating && !previous.length && await readCopy(build.shell).catch(() => null)) return true;
  // Files can disappear or change while an older window stays open.
  // Check decoded bytes again before replacing the last good offline copy.
  const cache = activating ? await caches.open(cacheName) : null;
  const files = await Promise.all(build.shell.map(async (file) => {
    const key = absolute(file);
    const response = cache ? await cache.match(key) : await caches.match(key, { cacheName });
    if (!usableResponse(file, response)) throw new TypeError("Invalid shell");
    const bytes = await response.arrayBuffer();
    if (!await matchesBuild(file, bytes)) throw new TypeError("Damaged shell");
    return { bytes, headers: shellHeaders(response.headers) };
  }));
  if (!current()) return;
  const write = shellRecord({ version: build.version, files }, current);
  writingCopy = write;
  const stored = await write.finally(() => {
    if (writingCopy === write) writingCopy = undefined;
  });
  // Retire only versions seen before this write, never a pending upgrade.
  if (stored && current()) {
    copyRevision++;
    previousVersions = [];
    await Promise.all(previous.map(key => caches.delete(key)));
    return true;
  }
}

async function readCopy(files) {
  if (!await caches.has(cacheName)) return;
  const copy = await shellRecord();
  if (copy?.version !== build.version || copy.files.length !== build.shell.length) return;
  return Promise.all(files.map(async (file) => {
    const { bytes, headers } = copy.files[build.shell.indexOf(file)];
    const response = new Response(bytes, { headers: shellHeaders(headers) });
    if (!usableResponse(file, response) || !await matchesBuild(file, bytes)) throw new TypeError("Invalid shell");
    return response;
  }));
}

async function readBackup(inspection) {
  if (!(await inspection)?.empty) return;
  // Activation may have let the page start while its first copy is still
  // being saved. Recheck within the same fallback deadline after a miss.
  const pending = writingCopy;
  const copy = await readCopy(build.shell);
  if (copy || !pending) return copy;
  if (await pending) return readCopy(build.shell);
}

let restoring;
async function restoreEmptyShell(responses) {
  // Never resurrect a deleted cache or replace a partially cached upgrade.
  if (!responses || !await caches.has(cacheName)) return;
  const cache = await caches.open(cacheName);
  if ((await cache.keys()).length || clearing || pendingShell.size) return readEntry();
  // Like an online repair, replace an empty cache that may discard writes.
  clearing = caches.delete(cacheName).finally(() => { clearing = undefined; });
  if (!await clearing) return;
  const fresh = await openForRepair();
  // The entry is already verified. Once its scripts are readable the first
  // tab can open it even if saving index.html is still blocked by another tab.
  const entry = responses[build.shell.indexOf("index.html")];
  const write = fresh.put(absolute("index.html"), entry.clone()).catch(() => {});
  pendingEntries.set(write, entry);
  const repair = trackRepair("index.html", write);
  await Promise.all(build.shell.map((file, index) =>
    file === "index.html" ? undefined : fresh.put(absolute(file), responses[index])));
  const result = await readEntry();
  if (result.missing?.length === 1 && result.missing[0] === "index.html") {
    return { response: entry, repair: boundedRead(repair) };
  }
  return result;
}

async function activate() {
  // Let clients start even if opening the offline database takes too long.
  // If the first write failed, try once more on the next navigation.
  checkedActivation = await checkActivation(true);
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
  const late = cached === null ? boundedRead(read) : null;
  const network = download(cached, late);
  // A navigation can miss a stylesheet that a previous page is still
  // saving. Race that repair against the network without delaying either.
  // Files being restored with the entry also depend on its database read.
  const limit = backupWrites.has(pending) ? entryFallbackMs : undefined;
  const fallback = late || (pending && boundedRead(pending.then(lookup), limit));
  if (!fallback) return network;

  const ready = (result) => result?.response?.ok ? result : Promise.reject();
  return Promise.any([network.then(ready), fallback.then(ready)]).catch(() => network);
}

async function readCache(key, name = cacheName) {
  // Access itself may throw before the browser even returns a promise.
  try {
    const response = await caches.match(key, { cacheName: name });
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

const entryFallbackMs = 1800;
async function preferEntry(download, backup, late) {
  if (!backup) return download;
  // Prefer an online upgrade when the cache is known to be empty up front.
  // After a slow lookup the usual network race is already in progress.
  if (!late) {
    const response = await boundedRead(download, entryFallbackMs);
    if (response) return response;
  }
  // A usable copy can win the race. A stalled database returns null,
  // while a missing or invalid copy leaves the network in charge.
  return Promise.race([download, backup.then((copy) => copy === undefined ? download : null)]);
}

// Headers alone can't start the app. Keep the network in the race with
// the offline copy until the whole document is available.
async function downloadEntry(request, signal) {
  const response = await fetch(request, { signal });
  if (response.type === "opaqueredirect") return { response };
  if (response.status >= 500) return { response: recoveryPage(true), offline: true };
  if (response.status !== 200 || !usableResponse("index.html", response)) return { response: recoveryPage(true) };
  const bytes = await response.clone().arrayBuffer();
  const html = new TextDecoder().decode(bytes);
  // A truncated or empty 200 can have the advertised length. Only an
  // empty named cache with an intact copy can fall back to this build.
  if (!/<\/(body|html)\s*>/i.test(html) || isEmptyShell(html)) {
    return { response: recoveryPage(true), offline: true };
  }
  return { response, bytes };
}

async function loadEntry(request, backup, late) {
  // The page's loading hint cannot run before the server sends a document.
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const entry = await preferEntry(downloadEntry(request, controller.signal), backup, late);
    if (entry) return entry;
    controller.abort();
    return { response: recoveryPage(), offline: true };
  } catch {
    return { response: recoveryPage(controller.signal.aborted), offline: !controller.signal.aborted };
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

function pendingEntry(missing, previous) {
  if (!missing?.length || !missing.every(file => previous.has(file))) return;
  // Only share this verified document while its write is pending and all
  // required scripts still match. Deleting the cache also removes those scripts.
  if (missing.length === 1 && missing[0] === "index.html") {
    const entry = pendingEntries.get(previous.get("index.html"));
    if (entry) return Promise.resolve({ response: entry.clone() });
  }
  const repairs = Promise.all(missing.map(file => previous.get(file))).then(readEntry);
  return boundedRead(repairs, 2500).catch(() => undefined);
}

async function navigate(request, key, previous, snapshot, late) {
  const running = restoring;
  // A slow cache can still prove it is empty during the second read window.
  // Share the network's fallback deadline so a cold database can finish
  // without delaying a healthy response or adding a second connection wait.
  const backup = !running && (snapshot?.empty || late)
    ? boundedRead(readBackup(late || snapshot), entryFallbackMs).catch(() => undefined)
    : null;
  // The network may already serve a newer release than this worker.
  // A second window can use a verified recovery already in progress.
  // Give the server the same chance to deliver an upgrade in either tab.
  const pending = pendingEntry(snapshot?.missing, previous);
  const fallback = backup || (running || pending)?.then(result => result?.response);
  const { response, bytes, offline } = await loadEntry(request, fallback, late);
  if (bytes && !response.redirected && (!snapshot || snapshot.missing.includes("index.html"))) {
    return { response, repair: repairEntry(key, response.clone(), bytes, snapshot?.empty, backup) };
  }
  if (response.status !== 503) return { response };
  const { missing = [], empty } = snapshot ?? await late ?? {};
  // A second, now offline, navigation can arrive before the first one's
  // verified write finishes. Never delay a healthy network response or wait
  // for optional assets, and keep the retry page available if storage hangs.
  const saved = await (pending || (late && pendingEntry(missing, previous)));
  if (saved?.response) return saved;
  if (offline && (empty || running || restoring)) {
    // A second tab may see only the first few writes. Share the repair but
    // give each navigation its own consumable response body.
    if (!running && !restoring) {
      // The backup already has a deadline. Start the shorter write budget
      // after it arrives, even if the network failed immediately.
      restoring = backup.then((copy) => boundedRead(restoreEmptyShell(copy)))
        .catch(() => undefined)
        .finally(() => { restoring = undefined; });
    }
    const recovered = await (running || restoring);
    if (recovered?.response) return { ...recovered, response: recovered.response.clone() };
  }
  return { response };
}

async function spareStyle(key, file) {
  // An older tab may have saved the very same stylesheet. Require the
  // current build's URL, bytes and MIME type, even for this temporary copy.
  for (const name of previousVersions) {
    const response = await readCache(key, name);
    if (usableResponse(file, response)) return response;
  }
  return (await readCopy([file]))?.[0];
}

const pendingStyles = new Map();
async function serve(request, key, file, clientId) {
  if (request.mode === "navigate") return { response: await fetch(request) };
  // WebKit can wait for the manifest before firing load. After cache loss
  // these small installation files are still part of the active worker.
  if (Object.hasOwn(build.embedded, file)) {
    const type = file.endsWith(".svg") ? "image/svg+xml" : "application/manifest+json";
    return { response: new Response(build.embedded[file], { headers: { "Content-Type": type } }) };
  }
  if (!file.endsWith(".css") || !build.shell.includes(file)) return downloadAsset(key, file);
  // WebKit requests the same sheet again when its media changes to "all".
  // Share the temporary response only within that page, never across retries.
  const id = clientId + ":" + file;
  const pending = pendingStyles.get(id);
  if (pending) return { response: pending.clone() };
  const download = downloadAsset(key, file);
  // A stalled stylesheet keeps the timer hidden until the page's load
  // fallback. Use verified local bytes while the online repair continues.
  const fresh = await boundedRead(download).catch(() => null);
  if (fresh?.response.ok) return fresh;
  const response = await boundedRead(spareStyle(key, file), 500).catch(() => null);
  if (!response) return download;
  const repair = download.then(result => result.repair);
  pendingStyles.set(id, response.clone());
  boundedRead(repair, 2500).catch(() => {}).finally(() => pendingStyles.delete(id));
  return { response, repair };
}

async function downloadAsset(key, file) {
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
      if (!checkedActivation) {
        checkedActivation = true;
        event.waitUntil(checkActivation());
      }
      const previous = new Map(pendingShell);
      respond(event, preferCache(readEntry, (snapshot, late) => navigate(request, url.href, previous, snapshot, late)));
      return;
    }
  }
  const file = assets.get(url.href);
  if (!file) return;
  const pending = pendingShell.get(file);
  const lookup = () => readCache(url.href).then((response) =>
    usableResponse(file, response) ? { response } : undefined);
  respond(event, preferCache(lookup, () => serve(request, url.href, file, event.clientId), pending));
});
