import { useLayoutEffect, useState } from "react";
import { readStorage, writeStorage, type SaveStatus } from "../storage";

const ANNOUNCED = "pomodoro:announced";

// Two windows can both have focus and see the old localStorage value.
// Serialize their claims, keeping just one ID outside the timer and backup.
function claim(id: string, take: (alreadyTaken: boolean) => boolean) {
  const fallback = () => take(false);
  try {
    const request = indexedDB.open(ANNOUNCED, 1);
    request.onupgradeneeded = () => request.result.createObjectStore("runs");
    request.onerror = request.onblocked = fallback;
    request.onsuccess = () => {
      const db = request.result;
      try {
        const tx = db.transaction("runs", "readwrite");
        const store = tx.objectStore("runs");
        const last = store.get("last");
        tx.onabort = fallback;
        last.onsuccess = () => {
          if (take(last.result === id)) store.put(id, "last");
        };
      } catch {
        fallback();
      } finally {
        db.close();
      }
    };
  } catch {
    // Some browsers disable IndexedDB even when local storage works.
    fallback();
  }
}

// Every window shows the result. Announce it in the first foreground window,
// including when all pages were hidden at the deadline.
export function useCompletionNotice(id: string | undefined, status: SaveStatus, isCurrent: () => boolean) {
  const [announced, setAnnounced] = useState<string>();

  useLayoutEffect(() => {
    if (!id || typeof id !== "string") return;
    const shared = status !== "temporary";
    const current = () => status !== "saved" || isCurrent();
    // A local-only announcement may have preceded a successful save.
    if (shared && current()) {
      const last = readStorage(ANNOUNCED);
      if (last === id) return;
      if (id === announced && last !== undefined) writeStorage(ANNOUNCED, id);
    }
    if (id === announced) return;

    const controller = new AbortController();
    const { signal } = controller;
    let pending = false;
    const ready = () => !signal.aborted && document.visibilityState === "visible" && document.hasFocus() && current();
    const take = (alreadyTaken: boolean) => {
      pending = false;
      if (!ready()) return false;
      controller.abort();
      if (shared) {
        // This copy also works across changes in IndexedDB availability.
        const last = readStorage(ANNOUNCED);
        if (last === id) return false;
        if (last !== undefined) writeStorage(ANNOUNCED, id);
      }
      if (!alreadyTaken) setAnnounced(id);
      return !alreadyTaken;
    };
    const check = () => {
      if (pending || !ready()) return;
      pending = true;
      if (shared) claim(id, take);
      else take(false);
    };
    window.addEventListener("focus", check, { signal });
    window.addEventListener("pageshow", check, { signal });
    document.addEventListener("visibilitychange", check, { signal });
    check();
    return () => controller.abort();
  }, [id, status, isCurrent, announced]);

  return !!id && id === announced;
}
