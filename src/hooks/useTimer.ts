import { useEffect, useState } from "react";
import { readStorage, writeStorage } from "../storage";

const KEY = "pomodoro:v1";
const DEFAULTS = { focus: 25, short: 5, long: 15 };
export type Mode = keyof typeof DEFAULTS;
type Session = { durations: typeof DEFAULTS; timer: Timer };

type Timer = {
  mode: Mode;
  durationMs: number;
  remainingMs: number;
  deadline: number | null;
  rounds: number;
};

function freshTimer(mode: Mode, minutes: number, rounds: number): Timer {
  const durationMs = minutes * 60_000;
  return { mode, durationMs, remainingMs: durationMs, deadline: null, rounds };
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

function restore(): Session {
  const initial = { durations: DEFAULTS, timer: freshTimer("focus", DEFAULTS.focus, 0) };
  const raw = readStorage(KEY);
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
  const [{ durations, timer }, setSession] = useState(restore);
  const { mode, deadline, remainingMs, durationMs, rounds } = timer;
  const running = deadline !== null;

  // A running timer is defined by its deadline. Avoid writing every display tick.
  const snapshot = JSON.stringify({
    durations, timer: { ...timer, remainingMs: running ? durationMs : remainingMs },
  });
  useEffect(() => writeStorage(KEY, snapshot), [snapshot]);

  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key === KEY || event.key === null) setSession(restore());
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);

  function switchMode(next: Mode) {
    const now = Date.now();
    setSession(({ durations, timer }) => ({
      durations, timer: freshTimer(next, durations[next], advance(timer, now).rounds),
    }));
  }

  function setDuration(mode: Mode, minutes: number) {
    setSession(({ durations, timer }) => ({
      durations: { ...durations, [mode]: minutes },
      timer: mode === timer.mode && timer.deadline === null
        ? freshTimer(mode, minutes, timer.rounds) : timer,
    }));
  }

  function toggleTimer() {
    const now = Date.now();
    setSession(({ timer, durations }) => {
      if (timer.deadline !== null) {
        return { durations, timer: { ...advance(timer, now), deadline: null } };
      }
      const next = timer.remainingMs === 0
        ? freshTimer(timer.mode, durations[timer.mode], timer.rounds) : timer;
      return { durations, timer: { ...next, deadline: now + next.remainingMs } };
    });
  }

  useEffect(() => {
    if (deadline === null) return;
    let timeout: number;
    // The deadline measures elapsed time. Callbacks only refresh the display.
    const refresh = () => {
      window.clearTimeout(timeout);
      const now = Date.now();
      setSession((state) => state.timer.deadline === deadline
        ? { ...state, timer: advance(state.timer, now) }
        : state);
      const left = deadline - now;
      if (left > 0) timeout = window.setTimeout(refresh, left % 1000 || 1000);
    };
    refresh();
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("pageshow", refresh);
    return () => {
      window.clearTimeout(timeout);
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("pageshow", refresh);
    };
  }, [deadline]);

  return {
    mode, rounds, running, durations, switchMode, toggleTimer, setDuration,
    remaining: Math.ceil(remainingMs / 1000),
    progress: 1 - remainingMs / durationMs,
  };
}
