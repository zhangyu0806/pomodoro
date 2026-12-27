import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { readStorage, writeStorage } from "../storage";

const KEY = "pomodoro:v1";
const DEFAULTS = { focus: 25, short: 5, long: 15 };
const LONG_BREAK_INTERVAL = 4;
export type Mode = keyof typeof DEFAULTS;
const MODES = Object.keys(DEFAULTS) as Mode[];
type Session = { durations: typeof DEFAULTS; timer: Timer };

type Totals = {
  rounds: number;
  daily?: { day: string; rounds: number; minutes: number };
};

type Timer = Totals & {
  mode: Mode;
  durationMs: number;
  remainingMs: number;
  deadline: number | null;
  paused?: boolean;
};

function localDay(time: number): string {
  const date = new Date(time);
  return `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}`;
}

function freshTimer(mode: Mode, minutes: number, { rounds, daily }: Totals = { rounds: 0 }): Timer {
  const durationMs = minutes * 60_000;
  return { mode, durationMs, remainingMs: durationMs, deadline: null, rounds, daily };
}

function start(timer: Timer, now: number): Timer {
  return { ...timer, deadline: now + timer.remainingMs, paused: false };
}

function configure(timer: Timer, durations: Session["durations"]): Session {
  const idle = timer.deadline === null && !timer.paused && timer.remainingMs === timer.durationMs;
  return {
    durations,
    timer: idle ? freshTimer(timer.mode, durations[timer.mode], timer) : timer,
  };
}

function advance(timer: Timer, now: number): Timer {
  if (timer.deadline === null) return timer;
  const remainingMs = Math.max(0, Math.min(timer.remainingMs, timer.deadline - now));
  if (remainingMs > 0) return { ...timer, remainingMs };
  const finished = { ...timer, remainingMs: 0, deadline: null };
  if (timer.mode !== "focus") return finished;

  // A tab can reopen days later. Credit the actual deadline and original duration.
  const day = localDay(timer.deadline);
  const previous = timer.daily?.day === day ? timer.daily : undefined;
  return {
    ...finished,
    rounds: timer.rounds + 1,
    daily: {
      day,
      rounds: (previous?.rounds ?? 0) + 1,
      minutes: (previous?.minutes ?? 0) + timer.durationMs / 60_000,
    },
  };
}

function validMinutes(value: number) {
  return Number.isInteger(value) && value >= 1 && value <= 60;
}

function restoreTotals(timer?: Timer): Totals {
  const rounds = timer && Number.isSafeInteger(timer.rounds) && timer.rounds >= 0 ? timer.rounds : 0;
  // Older saves only have a lifetime count. Never infer a date for those rounds.
  const daily = timer?.daily;
  if (!daily || typeof daily.day !== "string" ||
      !Number.isSafeInteger(daily.rounds) || daily.rounds < 1 || daily.rounds > rounds ||
      !Number.isSafeInteger(daily.minutes) || daily.minutes < daily.rounds ||
      daily.minutes > daily.rounds * 60) return { rounds, daily: undefined };
  return { rounds, daily };
}

function restore(raw: string | null): Session {
  const initial = { durations: DEFAULTS, timer: freshTimer("focus", DEFAULTS.focus) };
  if (!raw) return initial;
  try {
    const { durations: saved, timer }: Session = JSON.parse(raw);
    // Recover independent settings and counts even if the active timer is damaged.
    const durations = { ...DEFAULTS };
    for (const mode of MODES) {
      if (validMinutes(saved?.[mode])) durations[mode] = saved[mode];
    }
    const totals = restoreTotals(timer);
    const now = Date.now();
    if (!timer || !MODES.includes(timer.mode) ||
        !Number.isInteger(timer.durationMs) || !validMinutes(timer.durationMs / 60_000) ||
        !Number.isInteger(timer.remainingMs) || timer.remainingMs < 0 || timer.remainingMs > timer.durationMs ||
        (timer.deadline !== null && (timer.remainingMs === 0 || !Number.isSafeInteger(timer.deadline) ||
          timer.deadline <= 0 || timer.deadline > now + timer.durationMs))) {
      return { durations, timer: freshTimer("focus", durations.focus, totals) };
    }
    return configure(advance({ ...timer, ...totals }, now), durations);
  } catch {
    return initial;
  }
}

export function useTimer() {
  const [initial] = useState(() => readStorage(KEY) ?? null);
  const stored = useRef(initial);
  const pending = useRef<string | null>(null);
  const [storageError, setStorageError] = useState(false);
  const [{ durations, timer }, setSession] = useState(() => restore(initial));
  const [today, setToday] = useState(() => localDay(Date.now()));
  const { mode, deadline, remainingMs, durationMs, rounds } = timer;
  const running = deadline !== null;
  const paused = !running && remainingMs > 0 && (timer.paused === true || remainingMs < durationMs);
  const nextMode: Mode = mode !== "focus" ? "focus"
    : rounds % LONG_BREAK_INTERVAL === 0 ? "long" : "short";

  // A suspended tab may wake before its storage events arrive.
  const sync = useCallback(() => {
    const raw = readStorage(KEY);
    if (raw === undefined) {
      setStorageError(true);
      return false;
    }
    if (raw !== stored.current) {
      // A newer edit in another tab supersedes any local retry.
      stored.current = raw;
      pending.current = null;
      setStorageError(false);
      setSession(restore(raw));
      return true;
    }
    const next = pending.current;
    if (next !== null && next !== raw && !writeStorage(KEY, next)) {
      setStorageError(true);
      return false;
    }
    stored.current = next ?? raw;
    pending.current = null;
    setStorageError(false);
    return false;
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
      setToday(localDay(now));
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
    today: timer.daily?.day === today ? timer.daily : { rounds: 0, minutes: 0 },
    nextMode, startNext, durationChanged: durations[mode] * 60_000 !== durationMs,
    hasCustomDurations: MODES.some((m) => durations[m] !== DEFAULTS[m]),
    remaining: Math.ceil(remainingMs / 1000),
    progress: 1 - remainingMs / durationMs,
  };
}
