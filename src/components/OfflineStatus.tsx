import { useEffect, useState } from "react";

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

function CacheStatus() {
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
    </p>
  );
}
