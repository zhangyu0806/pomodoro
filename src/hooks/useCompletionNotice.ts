import { useLayoutEffect, useState } from "react";
import { readStorage, writeStorage, type SaveStatus } from "../storage";

const ANNOUNCED = "pomodoro:announced";

// Two foreground windows may both read the old localStorage value. Use a
// transaction to serialize their claims, retaining only the last run ID.
function claim(name: string, id: string, take: (alreadyTaken: boolean) => boolean) {
  const fallback = () => take(false);
  try {
    const request = indexedDB.open(name, 1);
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

function claimWhileVisible(
  id: string, signal: AbortSignal, ready: () => boolean,
  take: (alreadyTaken: boolean) => boolean, defer: () => void,
) {
  // Elect a last resort before waiting. When several windows wake together
  // their overdue timers can run before any asynchronous storage responses.
  const slot = `${ANNOUNCED}:pending`;
  const ticket = Math.random().toString(36);
  const nominated = writeStorage(slot, ticket);
  let done = false;
  function cancel() {
    done = true;
    window.clearTimeout(timeout);
    signal.removeEventListener("abort", cancel);
  }
  function finish(alreadyTaken: boolean) {
    if (done) return false;
    cancel();
    return take(alreadyTaken);
  }

  let timeout = window.setTimeout(() => {
    if (!ready()) return finish(false);
    // An open queued behind a blocked upgrade gets no blocked event.
    // Serialize retries separately, including when the nominee has left.
    timeout = window.setTimeout(() => {
      if (!nominated || readStorage(slot) === ticket) finish(false);
      else defer(); // The transaction can still complete. Allow refocus to retry.
    }, 600);
    claim(`${ANNOUNCED}:retry`, id, finish);
  }, 1000);
  signal.addEventListener("abort", cancel);
  claim(ANNOUNCED, id, finish);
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
      if (shared) claimWhileVisible(id, signal, ready, take, () => { pending = false; });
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
