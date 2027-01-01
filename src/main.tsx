import { StrictMode } from "react";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import App from "./App.tsx";
import "./styles/index.css";

// Attach the restored clock and its listeners before load or pageshow can fire.
const root = createRoot(document.getElementById("root")!);
flushSync(() => {
  root.render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
});

async function enableOffline() {
  try {
    const registration = await navigator.serviceWorker?.register("./sw.js");
    if (!registration) return false;
    // Registration can succeed before the worker has cached the app.
    const worker = registration.installing;
    if (worker?.state === "installing") {
      await new Promise<void>((resolve) => worker.addEventListener("statechange", () => resolve(), { once: true }));
    }
    return !!(registration.active || registration.waiting || (worker && worker.state !== "redundant"));
  } catch {
    // Some browser policies block even reading serviceWorker. Keep the online timer usable.
    return false;
  }
}

if (import.meta.env.PROD && !document.documentElement.hasAttribute("data-standalone")) {
  // Each attempt gets one retry on reconnect. Wait for its result even if
  // connectivity changes while the worker is still installing.
  function install() {
    const attempt = enableOffline();
    window.addEventListener("online", async () => {
      if (!await attempt) install();
    }, { once: true });
  }
  install();
}
