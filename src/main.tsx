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
    await navigator.serviceWorker?.register("./sw.js");
  } catch {
    // Some browser policies block even reading serviceWorker. Keep the online timer usable.
  }
}

if (import.meta.env.PROD && !document.documentElement.hasAttribute("data-standalone")) {
  void enableOffline();
}
