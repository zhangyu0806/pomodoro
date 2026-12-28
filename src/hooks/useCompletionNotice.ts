import { useLayoutEffect, useState } from "react";
import { readStorage, writeStorage, type SaveStatus } from "../storage";

const ANNOUNCED = "pomodoro:announced";
// An effect may restart for the same completion after the browser save changes.
// Never hand the notice to an obsolete ticket from this very document.
const WINDOW_ID = Math.random().toString(36);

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
  take: (alreadyTaken: boolean) => boolean,
) {
  // Elect a last resort before waiting. When several windows wake together
  // their overdue timers can run before any asynchronous storage responses.
  const slot = `${ANNOUNCED}:pending`;
  const ticket = id + "/" + WINDOW_ID;
  const waiting = new AbortController();
  const options = { signal: waiting.signal };
  let nominated = false;
  let standby = false;
  const ownsSlot = () => readStorage(slot) === ticket;
  // Refocusing must update the nomination even while the open is pending.
  function reclaim() {
    if (waiting.signal.aborted) return;
    nominated = ownsSlot() || writeStorage(slot, ticket);
    if (standby && nominated) {
      // Other waiting pages can wake on the same release. Let their writes
      // settle before checking which foreground window got the ticket.
      window.clearTimeout(timeout);
      timeout = window.setTimeout(recheck, 80);
    }
  }
  function leave() {
    // A previous nominee may already be hidden. Only a page that is still
    // in the foreground should pick up the released ticket.
    if (ownsSlot()) writeStorage(slot, "");
  }
  function handoff(event: StorageEvent) {
    if (event.key === ANNOUNCED && event.newValue === id) return cancel();
    if (event.key === slot && event.newValue === "" && ready() && readStorage(slot) === "") reclaim();
  }
  function recheck() {
    if (!ready() || ownsSlot()) return finish(false);
    if (readStorage(slot) === "") reclaim();
  }
  window.addEventListener("blur", leave, options);
  window.addEventListener("pagehide", leave, options);
  window.addEventListener("storage", handoff, options);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") leave();
  }, options);
  function cancel() {
    waiting.abort();
    window.clearTimeout(timeout);
    signal.removeEventListener("abort", cancel);
  }
  function finish(alreadyTaken: boolean) {
    if (waiting.signal.aborted) return false;
    cancel();
    return take(alreadyTaken);
  }

  function fallback() {
    if (waiting.signal.aborted) return;
    window.clearTimeout(timeout);
    if (!ready()) return finish(false);
    if (!nominated) {
      // Without a shared ticket use a second transaction for coordination.
      timeout = window.setTimeout(() => finish(false), 600);
      claim(`${ANNOUNCED}:retry`, id, finish);
      return;
    }
    // A queued upgrade may never dispatch a blocked event. Only the
    // nominee can speak now. Don't race it against another database.
    if (ownsSlot()) return finish(false);
    // The nominee may leave before its own timeout. Keep listening for a
    // handoff even if this window never loses focus in the meantime.
    standby = true;
    // File windows can share the save without receiving storage events.
    timeout = window.setTimeout(recheck, 850);
  }
  let timeout = window.setTimeout(() => {
    if (!ready()) return finish(false);
    // Separate file windows can temporarily see different storage snapshots.
    // Serialize the final check where Web Locks are available.
    try {
      if (nominated && navigator.locks) {
        // A suspended window can hold the lock too. Bound this wait and
        // abort the queued request when the ticket holder takes over.
        timeout = window.setTimeout(fallback, 1000);
        void navigator.locks.request(ANNOUNCED, options, fallback).catch(fallback);
        return;
      }
    } catch {
      // The browser can deny the lock even when its API is present.
    }
    fallback();
  }, 1000);
  signal.addEventListener("abort", cancel);
  reclaim();
  claim(ANNOUNCED, id, finish);

  return reclaim;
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
    let reclaim: (() => void) | undefined;
    const ready = () => !signal.aborted && document.visibilityState === "visible" && document.hasFocus() && current();
    const take = (alreadyTaken: boolean) => {
      reclaim = undefined;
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
      if (!ready()) return;
      if (reclaim) return reclaim();
      if (shared) reclaim = claimWhileVisible(id, signal, ready, take);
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
