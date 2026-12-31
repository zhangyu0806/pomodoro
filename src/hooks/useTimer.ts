import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { createBackup, type Backup, type RestoreResult, type RestoreSnapshot } from "../backup";
import { dayKey, recentDays } from "../history";
import { FILE_SYNC_MS, readStorage, writeStorage, type SaveStatus } from "../storage";
import { useCompletionNotice } from "./useCompletionNotice";
import {
  DEFAULTS, MODES, advance, configure, freshTimer, isPaused, newRun, originalDeadline, rawSession, readSession, validMinutes,
  type Mode, type Session, type Timer,
} from "../session";

const KEY = "pomodoro:v1";
const CHECKPOINT = "pomodoro:checkpoint";
const LONG_BREAK_INTERVAL = 4;

// Only this page can undo a discard. Statistics stay in the current timer.
type Discarded = {
  previous: Pick<Timer, "mode" | "durationMs" | "remainingMs" | "runId">;
  lastStart?: string | null;
};
type TimerView = Session & { discarded?: Discarded };
type PendingSave = { value: string; hasRecovery?: boolean; pausedRun?: string | null };

function settle(saved: Session): Session {
  return { ...saved, timer: advance(saved.timer, Date.now()) };
}

// Only running timers need a shared run ID. A failed pause keeps its source
// in memory for conflict resolution, out of the saved pause and backup.
function savedSession({ durations, timer }: Session) {
  // Older windows compare the serialized timer when a failed pause retries.
  // Keep the observation outside that comparison, alongside the timer.
  const { observedAt, completedRun, ...saved } = timer;
  return JSON.stringify({
    durations,
    timer: timer.deadline === null ? { ...saved, runId: undefined } : { ...saved, remainingMs: timer.durationMs },
    observedAt: timer.deadline === null ? undefined : observedAt,
    completedRun: timer.remainingMs === 0 ? completedRun : undefined,
  });
}

const EMPTY_SESSION = savedSession(readSession(null));

// Even a full start and reset in another window can leave identical saved
// bytes. Only the run ID matters, not when a tab last observed its clock.
function checkpointRun(): string | null | undefined {
  const point = readStorage(CHECKPOINT);
  if (!point) return point;
  try {
    const id = JSON.parse(point)?.runId;
    return typeof id === "string" ? id : null;
  } catch {
    return null;
  }
}

function restartedSince(lastStart?: string | null) {
  if (lastStart === undefined) return false;
  const latest = checkpointRun();
  return !!latest && latest !== lastStart;
}

// Pauses and imported completions have no shared run ID. Two backups can
// show the same time and round count but carry different work. Exclude
// next-round settings so an unrelated edit never cancels a valid press.
function progressKey(timer: Timer) {
  if (timer.remainingMs !== 0 && !isPaused(timer)) return null;
  return JSON.stringify([timer.durationMs, timer.remainingMs, timer.daily, timer.history]);
}

function reconcileRound(
  previous: string | null, edit: PendingSave | null, latest: Session,
  update: (timer: Timer) => Timer, runId?: string,
) {
  if (!previous || !edit) return null;
  const pending = edit.value;
  const local = rawSession(pending);
  if (!local) return null;
  const prior = local.timer;
  const pause = isPaused(prior);

  // Compare with the actual save, before today's clock or checkpoint can
  // reinterpret its deadline. Only a proven correction may change that time.
  const base = rawSession(previous);
  if (!base?.timer || !MODES.every((mode) => validMinutes(base.durations?.[mode]))) return null;
  const before = base.timer;
  const current = latest.timer;
  const edited = MODES.some(mode => local.durations[mode] !== base.durations[mode]);
  // Either window can wake first. A saved completion can arrive before
  // our last tick, or our local result can meet an overdue shared save.
  // Compare both results before merging settings for that specific run.
  const localResult = current.completedRun ? update(prior) : prior;
  if (before.deadline !== null && before.runId && localResult.completedRun === before.runId) {
    const completed = update(current);
    if (completed.completedRun !== before.runId || localResult.mode !== completed.mode ||
        localResult.rounds !== completed.rounds || progressKey(localResult) !== progressKey(completed)) return null;
    return mergeDurations(base, local, { ...latest, timer: completed });
  }
  if (current.deadline === null) {
    // Otherwise the last common save must already contain the same result.
    const same = current.remainingMs === 0 ? current.completedRun
      : isPaused(current) && edit.pausedRun && checkpointRun() === edit.pausedRun;
    if (!edited || !same || savedSession({ durations: base.durations, timer: current }) !== previous ||
        savedSession({ durations: local.durations, timer: current }) !== pending) return null;
    return mergeDurations(base, local, latest);
  }
  if (!before.deadline || before.runId !== runId) return null;
  // A new start may have exactly the same mode, duration and deadline.
  if (!pause && (!edited || !runId || prior.runId !== runId ||
      originalDeadline(prior) !== originalDeadline(before))) return null;
  const corrected = current.recoveredFrom === originalDeadline(before) && current.deadline < before.deadline;
  const comparable = { ...current, observedAt: before.observedAt };
  if (corrected) {
    comparable.deadline = before.deadline;
    comparable.recoveredFrom = before.recoveredFrom;
  }
  if (savedSession({ durations: base.durations, timer: comparable }) !== previous) return null;
  // Import and undo can construct the same timer in different property orders.
  // A local edit may change the remainder, never the mode, length or totals.
  if (prior.mode !== current.mode || prior.durationMs !== current.durationMs || prior.rounds !== current.rounds ||
      JSON.stringify(prior.daily) !== JSON.stringify(current.daily) ||
      JSON.stringify(prior.history) !== JSON.stringify(current.history)) return null;
  const timer = pause ? {
    ...current, remainingMs: prior.remainingMs, deadline: null, observedAt: undefined, recoveredFrom: undefined, paused: true,
  } : update(current);
  return mergeDurations(base, local, { ...latest, timer });
}

function mergeDurations(base: Session, local: Session, latest: Session) {
  const { timer } = latest;
  const durations = { ...latest.durations };
  let conflict = false;
  for (const mode of MODES) {
    const before = base.durations[mode];
    const edited = local.durations[mode];
    if (durations[mode] === before) durations[mode] = edited;
    else if (edited !== before && edited !== durations[mode]) conflict = true;
  }
  return { session: { durations, timer }, displaced: conflict ? { durations: local.durations, timer } : null };
}

// Wall time includes sleep. While this document is alive, the monotonic clock
// also tells us if the wall clock moved backwards since this round started.
function trackDeadline(
  { deadline, runId, completedRun, mode, durationMs, rounds }: Pick<Timer,
    "deadline" | "runId" | "completedRun" | "mode" | "durationMs" | "rounds">,
  original: number | null,
) {
  // Repeating a break leaves the focus total, duration and display unchanged.
  // A delayed action still belongs to the completion the user actually saw.
  const sameRound = (timer: Timer) =>
    timer.mode === mode && timer.durationMs === durationMs && timer.rounds === rounds &&
    (deadline === null ? timer.completedRun === completedRun : timer.runId === runId) &&
    (timer.deadline === deadline ||
      (original !== null && timer.deadline !== null && timer.recoveredFrom === original));
  let origin = Date.now() - Math.round(performance.now());
  return () => {
    const now = Date.now();
    const sample = now - Math.round(performance.now());
    origin = Math.max(origin, sample);
    const rollback = origin - sample;
    // Ignore differences caused by browser clock precision.
    const target = deadline !== null && rollback >= 1000 ? deadline - rollback : deadline;
    const correct = (timer: Timer) => {
      // A missed edit to next-round settings can still carry the old deadline,
      // or another tab may already have resumed it from the last checkpoint.
      if (deadline !== null && target !== null && target < deadline &&
          timer.deadline !== null && timer.deadline > target && sameRound(timer)) {
        return { ...timer, deadline: target, observedAt: now, recoveredFrom: original ?? deadline };
      }
      return timer;
    };
    return { now, target, sameRound, correct, update: (timer: Timer) => advance(correct(timer), now) };
  };
}

export function useTimer() {
  const [initial] = useState(() => readStorage(KEY) ?? null);
  const stored = useRef(initial);
  const pending = useRef<PendingSave | null>(null);
  const unsaved = useRef<string | null>(null);
  const [recovery, setRecovery] = useState<Backup | null>(null);
  const [saveStatus, setSaveStatus] = useState<SaveStatus>("saved");
  const pageOnly = saveStatus === "temporary";
  const [{ durations, timer, discarded }, setSession] = useState<TimerView>(
    () => settle(readSession(initial, readStorage(CHECKPOINT))),
  );
  // Opposite sides of the date line can share an instant of local midnight.
  const [today, setToday] = useState(() => dayKey(new Date()));
  const reschedule = useRef<((now: number, target: number | null) => void) | null>(null);
  const { mode, deadline, runId, remainingMs, durationMs, rounds, daily, history } = timer;
  const original = originalDeadline(timer);
  const completedRun = remainingMs === 0 ? timer.completedRun : undefined;
  const readClock = useMemo(
    () => trackDeadline({ deadline, runId, completedRun, mode, durationMs, rounds }, original),
    [deadline, original, runId, completedRun, mode, durationMs, rounds],
  );
  const totals = useMemo(() => ({ rounds, daily, history }), [rounds, daily, history]);
  const week = useMemo(() => recentDays(today, totals), [today, totals]);
  const running = deadline !== null;
  const paused = isPaused(timer);
  const discardedAt = discarded?.lastStart;
  const savedProgress = progressKey(timer);
  // Completed focus rounds have already been credited, including after a reload.
  const focusRound = remainingMs === 0 ? rounds : rounds + 1;
  const nextMode: Mode = mode !== "focus" ? "focus"
    : focusRound % LONG_BREAK_INTERVAL === 0 ? "long" : "short";

  const sharedChanged = useCallback((raw: string | null) =>
    raw !== stored.current || restartedSince(discardedAt) || restartedSince(pending.current?.pausedRun),
  [discardedAt]);

  // A suspended tab may wake before its storage events arrive.
  const sync = useCallback((clock = readClock()): Session | null => {
    // An explicit page-only import must never reconnect to the shared timer.
    if (pageOnly) return null;
    function failedSave() {
      const edit = pending.current?.value ?? null;
      // A fresh page opened while storage was unavailable may have no edits.
      const untouched = stored.current === null && edit === EMPTY_SESSION;
      unsaved.current = !untouched && edit !== stored.current ? edit : null;
      setSaveStatus("unavailable");
    }
    const raw = readStorage(KEY);
    if (raw === undefined) {
      failedSave();
      return null;
    }
    let received: Session | null = null;
    const edit = pending.current;
    if (sharedChanged(raw)) {
      // Compare the saved round before catching up. A settings edit can be
      // older than the deadline without any other tab having credited it.
      const latest = readSession(raw, readStorage(CHECKPOINT), clock.correct);
      const merged = reconcileRound(stored.current, edit, latest, clock.update, runId);
      received = merged?.session ?? settle(latest);
      // Sync the browser's save, but keep a displaced local edit available
      // for manual export in this tab. Never resurrect cleared storage.
      if (!raw) {
        setRecovery(null);
      } else if (!edit?.hasRecovery) {
        // A retry can merge several remote edits. Never replace the original
        // unsaved settings with an intermediate merge or a later reset.
        if (merged?.displaced) {
          setRecovery(createBackup(merged.displaced, clock.now));
        } else if (!merged && unsaved.current && unsaved.current !== savedSession(received)) {
          const local: Session = JSON.parse(unsaved.current);
          setRecovery(createBackup({ ...local, timer: clock.update(local.timer) }, clock.now));
        }
      }
      stored.current = raw;
      pending.current = merged && {
        pausedRun: edit?.pausedRun,
        value: savedSession(merged.session), hasRecovery: edit?.hasRecovery || !!merged.displaced,
      };
      setSession(received);
    }
    const next = pending.current?.value ?? null;
    if (next !== null && next !== raw && !writeStorage(KEY, next)) {
      failedSave();
      return received;
    }
    stored.current = next ?? raw;
    pending.current = null;
    unsaved.current = null;
    setSaveStatus("saved");
    return received;
  }, [readClock, pageOnly, runId, sharedChanged]);

  // Browser events can run just before a click. Publish the received
  // session and its handlers together: otherwise stored.current already
  // matches the new save, but Confirm, Undo or Pause still sees the old one.
  const receive = useCallback((clock?: ReturnType<typeof readClock>) =>
    flushSync(() => sync(clock)), [sync]);

  const snapshot = savedSession({ durations, timer });
  // A reload immediately after the UI changes must see the same saved state.
  useLayoutEffect(() => {
    if (pageOnly) return;
    if (pending.current?.value !== snapshot) {
      // A tab can edit a shared pause after reloading, when the timer has
      // no run ID. Pin that edit locally until it can be saved.
      const base = paused && stored.current && stored.current !== snapshot ? rawSession(stored.current)?.timer : null;
      pending.current = { value: snapshot, pausedRun: base && isPaused(base) ? checkpointRun() : undefined };
    }
    sync();
  }, [snapshot, sync, pageOnly, paused]);

  const checkFileSession = useCallback(() => {
    // A failed completion can already have been settled elsewhere. Check
    // for the next round, without retrying failed writes on every interval.
    if (pageOnly) return;
    if (pending.current && !completedRun) {
      const previous = stored.current;
      if (!previous || (!paused && (!runId || rawSession(previous)?.timer?.runId !== runId))) return;
    }
    const raw = readStorage(KEY);
    if (raw !== undefined && sharedChanged(raw)) return receive();
  }, [receive, pageOnly, paused, runId, completedRun, sharedChanged]);

  // A user action may arrive before the first timer callback after sleep.
  // Settle the original round before editing settings or exporting a copy.
  function reviewSession() {
    const latest = sync() ?? { durations, timer };
    const { now, update } = readClock();
    const current = { ...latest, timer: update(latest.timer) };
    reschedule.current?.(now, current.timer.deadline);
    if (current.timer !== latest.timer) setSession(current);
    return current;
  }

  // Pin a preview to the save we just read, before the asynchronous file read.
  function syncSnapshot(): RestoreSnapshot {
    const current = reviewSession();
    return { value: savedSession(current), lastStart: lastStart(current.timer) };
  }

  // A pause has no run ID in the portable timer. Restarting and pausing
  // can put back the exact same bytes before a click, restore or undo.
  // Compare only the run, since another tab may refresh its observation.
  function lastStart(current = timer): string | null | undefined {
    if (pageOnly || current.deadline !== null || current.remainingMs === 0) return;
    return checkpointRun();
  }

  function sessionForExport() {
    // If access returns on this very click, export the unsaved progress the
    // user could see. Otherwise honor any pause we missed from another tab.
    const protectLocal = unsaved.current === snapshot;
    const current = reviewSession();
    return protectLocal ? { durations, timer: readClock().update(timer) } : current;
  }

  function applyBackup(next: Session, expected: RestoreSnapshot, temporary = false): RestoreResult {
    const isolated = pageOnly || temporary;
    // Do not replace changes from another tab or an edit made during the preview.
    const shared = isolated ? null : readStorage(KEY);
    const latest = isolated ? undefined : lastStart();
    const restarted = latest && expected.lastStart !== undefined && latest !== expected.lastStart;
    if (expected.value !== snapshot || restarted || (!isolated && stored.current !== shared)) {
      reviewSession();
      return expected.value === snapshot && shared === undefined ? "unavailable" : null;
    }
    const { now, target, update } = readClock();
    // A restore or undo can leave both deadlines null, so the effect won't rerun.
    reschedule.current?.(now, target);
    if (target !== null && target <= now) {
      setSession({ durations, timer: update(timer) });
      return null;
    }
    // Use the same idle representation as a tab reading this value on startup.
    const restored = configure(next.timer, next.durations);
    const raw = JSON.stringify(restored);
    // Access may have returned while the preview stayed open. The read above
    // verified the current save, so let this write determine availability.
    if (!isolated) {
      if (!writeStorage(KEY, raw)) return "unavailable";
      stored.current = raw;
    }
    pending.current = null;
    unsaved.current = null;
    setSaveStatus(isolated ? "temporary" : "saved");
    setSession(restored);
    // Freeze the outgoing timer at confirmation, not at preview or undo time.
    const previous = createBackup({ durations, timer: update(timer) }, now).session;
    return { previous, after: { value: raw, lastStart: isolated ? undefined : lastStart(restored.timer) } };
  }

  // Read shared changes before queuing an action. Updated settings can coexist
  // with it, but a stale Pause must never resume a pause or stop a new round.
  function syncTimerAction(start?: Mode) {
    const clock = readClock();
    const received = sync(clock);
    if (!received) return true;
    // The window may not have received the setting shown by the other tab.
    if (start && received.durations[start] !== durations[start]) return false;
    const latest = received.timer;
    return clock.sameRound(latest) && (running || progressKey(latest) === savedProgress);
  }

  function switchMode(next: Mode) {
    if (!syncTimerAction()) return;
    const { now, update } = readClock();
    const source = pageOnly ? undefined : checkpointRun();
    reschedule.current?.(now, null);
    setSession(({ durations, timer }) => {
      const prior = update(timer);
      const { mode, durationMs, remainingMs } = prior;
      return {
        durations, timer: freshTimer(next, durations[next], prior),
        discarded: prior.deadline !== null || isPaused(prior)
          ? { previous: { mode, durationMs, remainingMs, runId: prior.runId }, lastStart: source } : undefined,
      };
    });
  }

  function undoDiscard() {
    if (!discarded || sync()) return false;
    reschedule.current?.(Date.now(), null);
    setSession({ durations, timer: { ...timer, ...discarded.previous, paused: true } });
    return true;
  }

  // Keep one-press starts for edits made before the press. Refresh the
  // proposal now so a later change during the press can be distinguished.
  function reviewMinutes(start: Mode) {
    return (sync()?.durations ?? durations)[start];
  }

  function startNext() {
    if (!syncTimerAction(nextMode)) return;
    const start = newRun(Date.now());
    setSession((state) => {
      if (state.timer.remainingMs !== 0) return state;
      const next = freshTimer(nextMode, state.durations[nextMode], state.timer);
      return { ...state, timer: start(next) };
    });
  }

  function setDuration(mode: Mode, minutes: number) {
    if (!validMinutes(minutes)) return;
    const latest = reviewSession();
    if (latest.durations[mode] !== durations[mode]) return;
    setSession(({ durations, timer }) => configure(timer, { ...durations, [mode]: minutes }));
  }

  function resetDurations() {
    const latest = reviewSession();
    if (MODES.some((mode) => latest.durations[mode] !== durations[mode])) return;
    setSession(({ timer }) => configure(timer, DEFAULTS));
  }

  function toggleTimer() {
    if (!syncTimerAction(running || paused ? undefined : mode)) return;
    const { now, update } = readClock();
    const start = newRun(now);
    setSession(({ timer, durations }) => {
      if (timer.deadline !== null) {
        const next = update(timer);
        return { durations, timer: {
          ...next, deadline: null, observedAt: undefined, recoveredFrom: undefined, paused: next.remainingMs > 0,
        } };
      }
      const next = timer.remainingMs === 0
        ? freshTimer(timer.mode, durations[timer.mode], timer) : timer;
      return { durations, timer: start(next) };
    });
  }

  // A visible timer must already have its clock, checkpoint and listeners.
  // Otherwise an immediate reload can lose progress before the first tick.
  useLayoutEffect(() => {
    let timeout: number;
    let lastFileCheck = 0;
    const hiddenFile = () => location.protocol === "file:" && document.visibilityState === "hidden";
    // After sleep even a same-day review may need a new delay until midnight.
    const schedule = (now: number, target: number | null) => {
      window.clearTimeout(timeout);
      setToday(dayKey(new Date(now)));
      const left = target === null ? 0 : target - now;
      if (left > 0) {
        timeout = window.setTimeout(tick, left % 1000 || 1000);
      } else {
        // Even a paused or idle page needs to roll over at local midnight.
        const midnight = new Date(now).setHours(24, 0, 0, 0);
        timeout = window.setTimeout(tick, midnight - now);
      }
      return left;
    };
    // The deadline measures elapsed time. Callbacks only refresh the display.
    const refresh = (reason?: "checkpoint" | "resume", clock = readClock()) => {
      const { now, target, update } = clock;
      const left = schedule(now, target);
      if (reason || target !== deadline) {
        lastFileCheck = now;
        if (reason ? sync(clock) : receive(clock)) return;
      } else if (hiddenFile() && now - lastFileCheck >= FILE_SYNC_MS) {
        // Reloaded WebKit files can miss storage events. Don't keep counting
        // down a paused or replaced timer in the tab title.
        lastFileCheck = now;
        if (checkFileSession()) return;
      }
      if (deadline === null) return;
      if (!pageOnly && reason === "checkpoint" && target === deadline && left > 0) {
        // Failed settings can coexist with this run. A failed new start must
        // leave the last observation of the browser's actual run intact.
        const raw = readStorage(KEY);
        const saved = raw && raw === stored.current ? rawSession(raw)?.timer : null;
        if (saved?.deadline === deadline && clock.sameRound(saved)) {
          writeStorage(CHECKPOINT, JSON.stringify({ deadline, runId, seen: now }));
        }
      }
      setSession((state) => state.timer.deadline === deadline && state.timer.runId === runId
        ? { ...state, timer: update(state.timer) }
        : state);
    };
    const tick = () => {
      const clock = readClock();
      // A callback queued for the same deadline must see the final title,
      // tally and save together. Ordinary countdown ticks can stay batched.
      if (clock.target === null || clock.target <= clock.now) {
        flushSync(() => refresh("resume", clock));
      } else {
        refresh(undefined, clock);
      }
    };
    const onPageState = (event: Event) => {
      // Save before a tab can be discarded. On return, commit the calendar,
      // countdown and title together before the browser paints the page.
      const leaving = event.type === "pagehide" ||
        (event.type === "visibilitychange" && document.visibilityState === "hidden");
      flushSync(() => refresh(leaving ? "checkpoint" : "resume"));
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key === KEY || event.key === null) receive();
    };
    reschedule.current = schedule;
    window.addEventListener("storage", onStorage);
    // An edit may already have arrived between first render and subscription.
    // Receiving another window's run in the background isn't a new
    // observation by the user. Keep that window's checkpoint intact.
    refresh(hiddenFile() ? "resume" : "checkpoint");
    document.addEventListener("visibilitychange", onPageState);
    window.addEventListener("pageshow", onPageState);
    window.addEventListener("focus", onPageState);
    window.addEventListener("pagehide", onPageState);
    return () => {
      reschedule.current = null;
      window.clearTimeout(timeout);
      window.removeEventListener("storage", onStorage);
      document.removeEventListener("visibilitychange", onPageState);
      window.removeEventListener("pageshow", onPageState);
      window.removeEventListener("focus", onPageState);
      window.removeEventListener("pagehide", onPageState);
    };
  }, [deadline, runId, readClock, sync, receive, checkFileSession, pageOnly]);

  // Track the completed round so that editing next-round settings keeps
  // the original reminder and its wait time.
  const isCurrent = useCallback(() => {
    const raw = readStorage(KEY);
    if (raw === undefined) return true;
    const previous = stored.current;
    if (raw !== previous) {
      // A claim can outlast a missed storage event. Check the latest round
      // now, then bring the UI up to date outside the notice's layout effect.
      queueMicrotask(() => {
        if (stored.current === previous) receive();
      });
      return settle(readSession(raw, readStorage(CHECKPOINT))).timer.completedRun === completedRun;
    }
    // A quota failure can leave the original deadline in the shared save.
    if (pending.current) return true;
    const saved = raw && rawSession(raw)?.timer;
    return !!saved && saved.deadline === null && saved.remainingMs === 0 && saved.completedRun === completedRun;
  }, [completedRun, receive]);
  const announce = useCompletionNotice(completedRun, saveStatus, isCurrent);

  return {
    mode, totals, running, paused, durations, switchMode, toggleTimer, setDuration, resetDurations, saveStatus, announce,
    week, sessionForExport, snapshot, syncSnapshot, checkFileSession, applyBackup, reviewMinutes, lastStart,
    recovery, dismissRecovery: () => {
      if (pending.current) pending.current.hasRecovery = false;
      setRecovery(null);
    },
    nextMode, startNext, discarded: discarded?.previous, undoDiscard, durationChanged: durations[mode] * 60_000 !== durationMs,
    hasCustomDurations: MODES.some((m) => durations[m] !== DEFAULTS[m]),
    deadline, runId: running ? runId : completedRun, savedProgress,
    remaining: Math.ceil(remainingMs / 1000),
    progress: 1 - remainingMs / durationMs,
  };
}
