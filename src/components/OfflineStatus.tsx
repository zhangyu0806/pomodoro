import { useEffect, useRef, useState } from "react";
import { downloadFile } from "../download";

export function OfflineStatus() {
  if (document.documentElement.hasAttribute("data-standalone")) {
    return (
      <p className="mt-2 text-[var(--color-text-muted)]">
        单文件版可直接离线使用。同一浏览器打开的副本可能共用记录。移动文件或更换浏览器前，请先导出备份。
      </p>
    );
  }
  return <CacheStatus />;
}

function PortableDownload({ integrity }: { integrity: string }) {
  const request = useRef<AbortController | null>(null);
  const [status, setStatus] = useState<"idle" | "loading" | "failed">("idle");
  useEffect(() => () => request.current?.abort(), []);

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
      setStatus("idle");
    } catch {
      setStatus("failed");
    } finally {
      window.clearTimeout(timeout);
      request.current = null;
    }
  }

  return (
    <span className="block mt-2">
      <button type="button" className="underline cursor-pointer" disabled={status === "loading"} onClick={download}>
        {status === "loading" ? "正在下载…" : "下载单文件版"}
      </button>
      {status === "failed" ? " · 下载失败，请联网刷新后重试。" : "，双击即可离线使用。进度需另行导出。"}
    </span>
  );
}

function CacheStatus() {
  const integrity = document.documentElement.dataset.portableIntegrity;
  const [ready, setReady] = useState<boolean | null>(null);

  useEffect(() => {
    let workers: ServiceWorkerContainer | undefined;
    try {
      workers = navigator.serviceWorker;
    } catch {
      // Some private browsing policies deny access to the worker container.
    }
    if (!workers) {
      setReady(false);
      return;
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
      const worker = workers?.controller;
      if (worker?.scriptURL !== new URL("./sw.js", location.href).href) {
        setReady(false);
        return;
      }
      // Ask the controlling version. A newer cache may still be waiting for old tabs.
      const { port1, port2 } = new MessageChannel();
      port = port1;
      function finish(value: boolean) {
        if (port !== port1) return;
        stop();
        setReady(value);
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
    workers.addEventListener("controllerchange", check);
    document.addEventListener("visibilitychange", check);
    window.addEventListener("offline", check);
    return () => {
      stop();
      workers.removeEventListener("controllerchange", check);
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("offline", check);
    };
  }, []);

  return (
    <p className="mt-2 text-[var(--color-text-muted)]" aria-live="polite">
      {ready === null ? "正在检查离线缓存…" : ready
        ? "离线缓存已就绪，可在此浏览器离线打开。"
        : "离线缓存尚未就绪，请联网后刷新。"}
      {ready === false && integrity && <PortableDownload integrity={integrity} />}
    </p>
  );
}
