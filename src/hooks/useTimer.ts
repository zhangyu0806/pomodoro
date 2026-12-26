import { useCallback, useEffect, useRef, useState } from "react";
import { readStorage, writeStorage } from "../storage";

const KEY = "pomodoro:v1";
const DEFAULTS = { focus: 25, short: 5, long: 15 };
const LONG_BREAK_INTERVAL = 4;
export type Mode = keyof typeof DEFAULTS;
type Session = { durations: typeof DEFAULTS; timer: Timer };

type Timer = {
  mode: Mode;
  durationMs: number;
  remainingMs: number;
  deadline: number | null;
  paused?: boolean;
  rounds: number;
};

function freshTimer(mode: Mode, minutes: number, rounds: number): Timer {
  const durationMs = minutes * 60_000;
  return { mode, durationMs, remainingMs: durationMs, deadline: null, rounds };
}

function start(timer: Timer, now: number): Timer {
  return { ...timer, deadline: now + timer.remainingMs, paused: false };
}

function configure(timer: Timer, durations: Session["durations"]): Session {
  const idle = timer.deadline === null && !timer.paused && timer.remainingMs === timer.durationMs;
  return {
    durations,
    timer: idle ? freshTimer(timer.mode, durations[timer.mode], timer.rounds) : timer,
  };
}

function advance(timer: Timer, now: number): Timer {
  if (timer.deadline === null) return timer;
  const remainingMs = Math.max(0, Math.min(timer.remainingMs, timer.deadline - now));
  if (remainingMs > 0) return { ...timer, remainingMs };
  return {
    ...timer,
    remainingMs: 0,
    deadline: null,
    rounds: timer.rounds + (timer.mode === "focus" ? 1 : 0),
  };
}

function validMinutes(value: number) {
  return Number.isInteger(value) && value >= 1 && value <= 60;
}

function restore(raw: string | null): Session {
  const initial = { durations: DEFAULTS, timer: freshTimer("focus", DEFAULTS.focus, 0) };
  if (!raw) return initial;
  try {
    const { durations, timer }: Session = JSON.parse(raw);
    const now = Date.now();
    if (!durations || !timer ||
        ![durations.focus, durations.short, durations.long].every(validMinutes) ||
        typeof timer.mode !== "string" || !Object.hasOwn(DEFAULTS, timer.mode) ||
        !Number.isInteger(timer.durationMs) || !validMinutes(timer.durationMs / 60_000) ||
        !Number.isInteger(timer.remainingMs) || timer.remainingMs < 0 || timer.remainingMs > timer.durationMs ||
        !Number.isSafeInteger(timer.rounds) || timer.rounds < 0 ||
        (timer.deadline !== null && (!Number.isSafeInteger(timer.deadline) ||
          timer.deadline <= 0 || timer.deadline > now + timer.durationMs))) return initial;
    return { durations, timer: advance(timer, now) };
  } catch {
    return initial;
  }
}

export function useTimer() {
  const [initial] = useState(() => readStorage(KEY));
  const stored = useRef(initial);
  const [{ durations, timer }, setSession] = useState(() => restore(initial));
  const { mode, deadline, remainingMs, durationMs, rounds } = timer;
  const running = deadline !== null;
  const paused = !running && remainingMs > 0 && (timer.paused === true || remainingMs < durationMs);
  const nextMode: Mode = mode !== "focus" ? "focus"
    : rounds % LONG_BREAK_INTERVAL === 0 ? "long" : "short";

  // A suspended tab may wake before its storage events arrive.
  const sync = useCallback(() => {
    const raw = readStorage(KEY);
    if (raw === stored.current) return false;
    stored.current = raw;
    setSession(restore(raw));
    return true;
  }, []);

  // A running timer is defined by its deadline. Avoid writing every display tick.
  const snapshot = JSON.stringify({
    durations, timer: { ...timer, remainingMs: running ? durationMs : remainingMs },
  });
  useEffect(() => {
    if (sync() || stored.current === snapshot) return;
    if (writeStorage(KEY, snapshot)) stored.current = snapshot;
  }, [snapshot, sync]);

  function switchMode(next: Mode) {
    const now = Date.now();
    setSession(({ durations, timer }) => ({
      durations, timer: freshTimer(next, durations[next], advance(timer, now).rounds),
    }));
  }

  function startNext() {
    const now = Date.now();
    setSession((state) => {
      if (state.timer.remainingMs !== 0) return state;
      const next = freshTimer(nextMode, state.durations[nextMode], state.timer.rounds);
      return { ...state, timer: start(next, now) };
    });
  }

  function setDuration(mode: Mode, minutes: number) {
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
        ? freshTimer(timer.mode, durations[timer.mode], timer.rounds) : timer;
      return { durations, timer: start(next, now) };
    });
  }

  useEffect(() => {
    let timeout: number;
    // The deadline measures elapsed time. Callbacks only refresh the display.
    const refresh = (event?: Event) => {
      window.clearTimeout(timeout);
      const now = Date.now();
      const left = deadline === null ? 0 : deadline - now;
      if (left > 0) timeout = window.setTimeout(refresh, left % 1000 || 1000);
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
    mode, rounds, running, paused, durations, switchMode, toggleTimer, setDuration, resetDurations,
    nextMode, startNext, durationChanged: durations[mode] * 60_000 !== durationMs,
    hasCustomDurations: (Object.keys(DEFAULTS) as Mode[]).some((m) => durations[m] !== DEFAULTS[m]),
    remaining: Math.ceil(remainingMs / 1000),
    progress: 1 - remainingMs / durationMs,
  };
}
