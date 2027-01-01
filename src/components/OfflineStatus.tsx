import { useEffect, useRef, useState } from "react";
import { downloadFile } from "../download";

export function OfflineStatus({ open }: { open: boolean }) {
  if (document.documentElement.hasAttribute("data-standalone")) {
    if (!open) return null;
    return (
      <p className="mt-2 text-[var(--color-text-muted)]">
        单文件版可直接离线使用。同一浏览器打开的副本可能共用记录。移动文件或更换浏览器前，请先导出备份。
      </p>
    );
  }
  return <CacheStatus open={open} />;
}

function PortableDownload({ integrity, open, offer }: { integrity: string; open: boolean; offer: boolean }) {
  const request = useRef<AbortController | null>(null);
  const [status, setStatus] = useState<"idle" | "loading" | "failed" | "sent">("idle");
  useEffect(() => () => request.current?.abort(), []);
  // A cache check can finish while the download is in flight. Keep the
  // request and any retry available, including while the panel is closed.
  useEffect(() => {
    if (!open && status === "sent") setStatus("idle");
  }, [open, status]);

  async function download() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    const timeout = window.setTimeout(() => controller.abort(), 15_000);
    setStatus("loading");
    try {
      const response = await fetch("./pomodoro.html", {
        cache: "no-store", integrity, signal: controller.signal,
      });
      if (!response.ok) throw new Error("Standalone file unavailable");
      const blob = await response.blob();
      if (controller.signal.aborted) throw new Error("Standalone download cancelled");
      downloadFile(blob, "番茄钟.html");
      setStatus("sent");
    } catch {
      setStatus("failed");
    } finally {
      window.clearTimeout(timeout);
      request.current = null;
    }
  }

  if (!open || (!offer && status === "idle")) return null;
  return (
    <span className="block mt-2">
      <button type="button" className="underline cursor-pointer" aria-disabled={status === "loading"} onClick={download}>
        {status === "loading" ? "正在下载…" : "下载单文件版"}
      </button>
      {status === "failed" ? " · 下载失败，请联网后重试。若需刷新，请先备份进度。"
        : status === "sent" ? " · 已请求浏览器保存。进度需另行导出。"
        : "，双击即可离线使用。进度需另行导出。"}
    </span>
  );
}

function CacheStatus({ open }: { open: boolean }) {
  const integrity = document.documentElement.dataset.portableIntegrity;
  const [ready, setReady] = useState<boolean | null>(null);
  const [waiting, setWaiting] = useState(false);
  const [offer, setOffer] = useState(false);

  useEffect(() => {
    if (!open) {
      setReady(null);
      setWaiting(false);
      setOffer(false);
      return;
    }
    function report(available: boolean) {
      setReady(available);
      // A user may have focused or pressed the button but not yet clicked.
      // Keep the option in place until the panel is closed.
      if (!available) setOffer(true);
    }
    let workers: ServiceWorkerContainer | undefined;
    try {
      workers = navigator.serviceWorker;
    } catch {
      // Some private browsing policies deny access to the worker container.
    }
    if (!workers) {
      report(false);
      return;
    }

    const script = new URL("./sw.js", location.href).href;
    let updates: AbortController | undefined;
    async function watchUpdates(service: ServiceWorkerContainer, signal: AbortSignal) {
      // The active cache and a fully installed replacement can coexist until
      // the last tab closes. An installing worker may still fail its checks.
      let registration: ServiceWorkerRegistration | undefined;
      try {
        registration = await service.getRegistration();
      } catch {
        // Registration details may be private even with a working cache.
      }
      if (signal.aborted) return;
      if (registration?.scope !== new URL("./", location.href).href) {
        setWaiting(false);
        return;
      }
      const refresh = () => {
        const next = registration.waiting;
        setWaiting(next?.scriptURL === script && next.state === "installed");
        registration.installing?.addEventListener("statechange", refresh, { signal });
        next?.addEventListener("statechange", refresh, { signal });
      };
      registration.addEventListener("updatefound", refresh, { signal });
      refresh();
    }

    let port: MessagePort | undefined;
    let timeout: number;
    function stop() {
      window.clearTimeout(timeout);
      port?.close();
      port = undefined;
    }
    function check() {
      stop();
      updates?.abort();
      if (workers?.controller?.scriptURL !== script) {
        setWaiting(false);
        report(false);
        return;
      }
      const worker = workers.controller;
      updates = new AbortController();
      void watchUpdates(workers, updates.signal);
      // Ask the controlling version. A newer cache may still be waiting for old tabs.
      const { port1, port2 } = new MessageChannel();
      port = port1;
      function finish(value: boolean) {
        if (port !== port1) return;
        stop();
        report(value);
      }
      port1.onmessage = (event) => finish(event.data === true);
      timeout = window.setTimeout(() => finish(false), 3000);
      try {
        worker.postMessage("pomodoro:check-offline", [port2]);
      } catch {
        finish(false);
      }
    }
    check();
    // A second window can lose or repair the shared cache while this
    // panel stays visible and the controlling worker remains unchanged.
    const events = new AbortController();
    const options = { signal: events.signal };
    workers.addEventListener("controllerchange", check, options);
    document.addEventListener("visibilitychange", check, options);
    for (const event of ["focus", "pageshow", "online", "offline"]) {
      window.addEventListener(event, check, options);
    }
    return () => {
      events.abort();
      stop();
      updates?.abort();
    };
  }, [open]);

  return (
    <p className="mt-2 text-[var(--color-text-muted)]" aria-live="polite">
      {!open ? null : ready === null ? "正在检查离线缓存…" : ready
        ? "离线缓存已就绪，可在此浏览器离线打开。"
        : waiting ? "当前版本的离线缓存尚未就绪。"
        : "离线缓存尚未就绪。请保持联网，刷新前先导出备份。"}
      {waiting && (
        <span className="block mt-2">新版已下载。请先导出未保存的进度，关闭所有番茄钟网页和应用窗口后再打开。</span>
      )}
      {integrity && <PortableDownload integrity={integrity} open={open} offer={offer} />}
    </p>
  );
}
