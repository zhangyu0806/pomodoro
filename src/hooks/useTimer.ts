import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { recentDays } from "../history";
import { readStorage, writeStorage } from "../storage";
import {
  DEFAULTS, MODES, advance, configure, freshTimer, isPaused, restore, start, validMinutes,
  type Mode, type Session,
} from "../session";

const KEY = "pomodoro:v1";
const LONG_BREAK_INTERVAL = 4;

export function useTimer() {
  const [initial] = useState(() => readStorage(KEY) ?? null);
  const stored = useRef(initial);
  const pending = useRef<string | null>(null);
  const [storageError, setStorageError] = useState(false);
  const [{ durations, timer }, setSession] = useState(() => restore(initial));
  const [today, setToday] = useState(() => new Date().setHours(0, 0, 0, 0));
  const { mode, deadline, remainingMs, durationMs, rounds, daily, history } = timer;
  const week = useMemo(() => recentDays(today, { rounds, daily, history }), [today, rounds, daily, history]);
  const running = deadline !== null;
  const paused = isPaused(timer);
  const nextMode: Mode = mode !== "focus" ? "focus"
    : rounds % LONG_BREAK_INTERVAL === 0 ? "long" : "short";

  // A suspended tab may wake before its storage events arrive.
  const sync = useCallback((): Session | null => {
    const raw = readStorage(KEY);
    if (raw === undefined) {
      setStorageError(true);
      return null;
    }
    if (raw !== stored.current) {
      // A newer edit in another tab supersedes any local retry.
      stored.current = raw;
      pending.current = null;
      setStorageError(false);
      const latest = restore(raw);
      setSession(latest);
      return latest;
    }
    const next = pending.current;
    if (next !== null && next !== raw && !writeStorage(KEY, next)) {
      setStorageError(true);
      return null;
    }
    stored.current = next ?? raw;
    pending.current = null;
    setStorageError(false);
    return null;
  }, []);

  // A running timer is defined by its deadline. Avoid writing every display tick.
  const snapshot = JSON.stringify({
    durations, timer: { ...timer, remainingMs: running ? durationMs : remainingMs },
  });
  // A reload immediately after the UI changes must see the same saved state.
  useLayoutEffect(() => {
    pending.current = snapshot;
    sync();
  }, [snapshot, sync]);

  function sessionForExport() {
    // Another tab may have paused while this page's storage events were delayed.
    return sync() ?? { durations, timer };
  }

  function applyBackup(next: Session, expected: string) {
    // Do not replace changes from another tab or an edit made during the preview.
    if (expected !== snapshot || stored.current !== readStorage(KEY)) {
      sync();
      return false;
    }
    // A user action can run before the first timer callback after waking from sleep.
    const now = Date.now();
    if (deadline !== null && deadline <= now) {
      setSession({ durations, timer: advance(timer, now) });
      return false;
    }
    const raw = JSON.stringify(next);
    if (storageError || !writeStorage(KEY, raw)) return false;
    stored.current = raw;
    pending.current = null;
    setSession(next);
    return true;
  }

  function switchMode(next: Mode) {
    const now = Date.now();
    setSession(({ durations, timer }) => ({
      durations, timer: freshTimer(next, durations[next], advance(timer, now)),
    }));
  }

  function startNext() {
    const now = Date.now();
    setSession((state) => {
      if (state.timer.remainingMs !== 0) return state;
      const next = freshTimer(nextMode, state.durations[nextMode], state.timer);
      return { ...state, timer: start(next, now) };
    });
  }

  function setDuration(mode: Mode, minutes: number) {
    if (!validMinutes(minutes)) return;
    setSession(({ durations, timer }) => configure(timer, { ...durations, [mode]: minutes }));
  }

  function resetDurations() {
    setSession(({ timer }) => configure(timer, DEFAULTS));
  }

  function toggleTimer() {
    const now = Date.now();
    setSession(({ timer, durations }) => {
      if (timer.deadline !== null) {
        const next = advance(timer, now);
        return { durations, timer: { ...next, deadline: null, paused: next.remainingMs > 0 } };
      }
      const next = timer.remainingMs === 0
        ? freshTimer(timer.mode, durations[timer.mode], timer) : timer;
      return { durations, timer: start(next, now) };
    });
  }

  useEffect(() => {
    let timeout: number;
    // The deadline measures elapsed time. Callbacks only refresh the display.
    const refresh = (event?: Event) => {
      window.clearTimeout(timeout);
      const now = Date.now();
      setToday(new Date(now).setHours(0, 0, 0, 0));
      const left = deadline === null ? 0 : deadline - now;
      if (left > 0) {
        timeout = window.setTimeout(refresh, left % 1000 || 1000);
      } else {
        // Even a paused or idle page needs to roll over at local midnight.
        const midnight = new Date(now).setHours(24, 0, 0, 0);
        timeout = window.setTimeout(refresh, midnight - now);
      }
      if ((event || left <= 0) && sync()) return;
      if (deadline === null) return;
      setSession((state) => state.timer.deadline === deadline
        ? { ...state, timer: advance(state.timer, now) }
        : state);
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key === KEY || event.key === null) sync();
    };
    refresh();
    window.addEventListener("storage", onStorage);
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("pageshow", refresh);
    return () => {
      window.clearTimeout(timeout);
      window.removeEventListener("storage", onStorage);
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("pageshow", refresh);
    };
  }, [deadline, sync]);

  return {
    mode, rounds, running, paused, durations, switchMode, toggleTimer, setDuration, resetDurations, storageError,
    week, sessionForExport, snapshot, applyBackup,
    nextMode, startNext, durationChanged: durations[mode] * 60_000 !== durationMs,
    hasCustomDurations: MODES.some((m) => durations[m] !== DEFAULTS[m]),
    remaining: Math.ceil(remainingMs / 1000),
    progress: 1 - remainingMs / durationMs,
  };
}
