import { useLayoutEffect, useState } from "react";
import { flushSync } from "react-dom";
import { readStorage, writeStorage, type SaveStatus } from "../storage";

const ANNOUNCED = "pomodoro:announced";
const PENDING = `${ANNOUNCED}:pending`;
const RETRY = `${ANNOUNCED}:retry`;
// An effect may restart for the same completion after the browser save changes.
// Never hand the notice to an obsolete ticket from this very document.
const WINDOW_ID = Math.random().toString(36);

function remember(id: string) {
  // Shorten the existing ticket first. A full store can still accept this
  // even if there isn't room to create the separate last-announcement key.
  writeStorage(PENDING, id);
  writeStorage(ANNOUNCED, id);
}

// Two foreground windows may both read the old localStorage value. Use a
// transaction to serialize their claims, retaining only the last run ID.
function claim(name: string, id: string, take: (alreadyTaken: boolean, previous?: string) => boolean) {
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
          if (take(last.result === id, last.result)) store.put(id, "last");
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
  const prefix = id + "/";
  const ticket = prefix + WINDOW_ID;
  const contenders = new Set([ticket]);
  const waiting = new AbortController();
  const options = { signal: waiting.signal };
  let nominated = false;
  let standby = false;
  let retried = false;
  let lookup: number | undefined;
  let delivered = false;
  let replaced: string | undefined;
  const ownsSlot = () => readStorage(PENDING) === ticket;
  // Refocusing must update the nomination even while the open is pending.
  function reclaim() {
    if (waiting.signal.aborted) return;
    const current = readStorage(PENDING);
    if (current === id) return cancel();
    if (current?.startsWith(prefix)) contenders.add(current);
    nominated = current === ticket || writeStorage(PENDING, ticket);
    if (standby && (nominated || current === "")) {
      // Give other writers a turn if a new nomination no longer fits.
      // The final check has already waited for the previous nominee.
      window.clearTimeout(timeout);
      timeout = window.setTimeout(recheck, nominated || retried ? 80 : 600);
    }
  }
  function leave() {
    if (standby) {
      window.clearTimeout(timeout);
      // Losing focus cancels this wait, not the next one. The next owner
      // can leave without a storage event after this window returns.
      retried = false;
    }
    // A previous nominee may already be hidden. Only a page that is still
    // in the foreground should pick up the released ticket.
    if (ownsSlot()) writeStorage(PENDING, "");
  }
  function handoff(event: StorageEvent) {
    if ((event.key === ANNOUNCED || event.key === PENDING) && event.newValue === id) return cancel();
    if (event.key !== PENDING) return;
    if (event.newValue?.startsWith(prefix)) contenders.add(event.newValue);
    if (event.newValue !== "") return;
    if (event.oldValue) contenders.delete(event.oldValue);
    // Two processes can both see a vacant slot and read back their own
    // write. Prefer the same candidate on both sides of a handoff.
    if (ready() && [...contenders].sort()[0] === ticket && readStorage(PENDING) === "") reclaim();
  }
  function recheck() {
    if (!ready()) return finish(false);
    if (ownsSlot()) return deliver();
    if (readStorage(ANNOUNCED) === id) return cancel();
    // A released ticket can be too large to write back at quota. If the
    // slot stayed vacant, the shorter receipt can still prevent a replay.
    if (readStorage(PENDING) === "") return nominated ? reclaim() : deliver();
    // A later nominee can leave just after this check, or close without
    // releasing its ticket. Give it one more chance before a final election.
    if (retried) return;
    retried = true;
    timeout = window.setTimeout(() => {
      if (!ready()) return finish(false);
      if (readStorage(ANNOUNCED) === id) return cancel();
      const owner = readStorage(PENDING);
      if (owner === "" || (owner?.startsWith(prefix) && !contenders.has(owner))) return reclaim();
      if (!owner?.startsWith(prefix)) return;
      // A discarded window may never release its ticket. Without a lock,
      // repeat the shared election (including its settling delay) once.
      const reelect = () => {
        if (waiting.signal.aborted || !ready() || readStorage(ANNOUNCED) === id) return;
        if (readStorage(PENDING) === owner) reclaim();
      };
      try {
        const locks = navigator.locks;
        if (!locks) return reelect();
        // ifAvailable cannot be paired with a signal. Check cancellation
        // inside the callback. A busy lock still protects a live owner.
        void locks.request(ANNOUNCED, { ifAvailable: true }, lock => {
          if (lock && !waiting.signal.aborted && readStorage(PENDING) === owner) deliver();
        }).catch(reelect);
      } catch {
        reelect();
      }
    }, 850);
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
    window.clearTimeout(lookup);
    signal.removeEventListener("abort", cancel);
  }
  // When both databases held the same receipt, the slower one can safely
  // replace it too. A different receipt might already belong to a newer round.
  function canCatchUp(last?: string) {
    return last === undefined || last === replaced;
  }
  function finish(alreadyTaken: boolean, previous?: string) {
    if (waiting.signal.aborted) return delivered && canCatchUp(previous);
    cancel();
    replaced = previous;
    delivered = take(alreadyTaken);
    return delivered;
  }

  function deliver() {
    if (!ready()) return finish(false);
    flushSync(() => finish(false));
  }

  function fallback() {
    if (waiting.signal.aborted || standby) return;
    window.clearTimeout(timeout);
    if (!ready()) return finish(false);
    if (!nominated) {
      // Without a shared ticket use a second transaction for coordination.
      timeout = window.setTimeout(() => finish(false), 600);
      claim(RETRY, id, finish);
      return;
    }
    // A queued upgrade may never dispatch a blocked event. Only the
    // nominee can speak now. Don't race it against another database.
    if (ownsSlot()) return deliver();
    // The nominee may leave before its own timeout. Keep listening for a
    // handoff even if this window never loses focus in the meantime.
    standby = true;
    // File windows can share the save without receiving storage events.
    timeout = window.setTimeout(recheck, 700);
  }
  let timeout = window.setTimeout(() => {
    if (!ready()) return finish(false);
    // Serialize the nominee's final check across file windows with different
    // storage snapshots. A standby should start watching for a handoff now,
    // without first waiting in the nominee's lock queue.
    try {
      if (nominated && ownsSlot() && navigator.locks) {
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
  // A full store and a blocked primary database can leave the retry
  // database as the only receipt after a reload. Check it before claiming,
  // but don't let a queued upgrade there stall the primary transaction.
  function startClaim(retryReceipt?: string) {
    if (lookup === undefined || waiting.signal.aborted) return;
    window.clearTimeout(lookup);
    lookup = undefined;
    claim(ANNOUNCED, id, (taken, previous) => {
      const active = !waiting.signal.aborted;
      const save = finish(taken, previous);
      if (active && save && readStorage(PENDING) !== id && readStorage(ANNOUNCED) !== id) {
        // A full store can leave the main database as the only receipt.
        // Protect a reload while it is blocked, without replacing a newer
        // round that arrived after the retry lookup (or during its timeout).
        claim(RETRY, id, (_, last) => retryReceipt === undefined ? canCatchUp(last) : last === retryReceipt);
      }
      return save;
    });
  }
  if (!waiting.signal.aborted) {
    lookup = window.setTimeout(startClaim, 120);
    claim(RETRY, id, (alreadyTaken, previous) => {
      if (alreadyTaken) return finish(true, previous);
      startClaim(previous);
      return false;
    });
  }

  return reclaim;
}

// Every window shows the result. Announce it in the first foreground window,
// including when all pages were hidden at the deadline.
export function useCompletionNotice(id: string | undefined, status: SaveStatus, isCurrent: () => boolean) {
  const [announced, setAnnounced] = useState<string>();

  useLayoutEffect(() => {
    if (!id || typeof id !== "string") return;
    const shared = status !== "temporary";
    const current = () => !shared || isCurrent();
    // A local-only announcement may have preceded a successful save.
    if (shared && current()) {
      const last = readStorage(ANNOUNCED);
      if (last === id) return;
      if (id === announced && last !== undefined) remember(id);
    }
    if (id === announced) return;

    const controller = new AbortController();
    const { signal } = controller;
    let reclaim: (() => void) | undefined;
    const foreground = () => document.visibilityState === "visible" && document.hasFocus();
    const ready = () => !signal.aborted && foreground() && current();
    const take = (alreadyTaken: boolean) => {
      reclaim = undefined;
      if (!ready()) return false;
      controller.abort();
      if (shared) {
        // Both database and timeout claims must be visible to a standby
        // window that may still see an older value for one of the keys.
        if (readStorage(ANNOUNCED) === id || readStorage(PENDING) === id) return false;
        remember(id);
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
    if (shared && !foreground()) {
      // A full store may leave only a database receipt. Read it while
      // this window waits for focus, before an upgrade can block both
      // databases. Never claim an unannounced round in the background.
      claim(RETRY, id, (alreadyTaken) => {
        if (alreadyTaken && !signal.aborted && current()) {
          controller.abort();
          remember(id);
        }
        return false;
      });
    } else check();
    return () => controller.abort();
  }, [id, status, isCurrent, announced]);

  return !!id && id === announced;
}
