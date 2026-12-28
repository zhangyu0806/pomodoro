import { creditFocus, restoreTotals, type Totals } from "./history";

export const DEFAULTS = { focus: 25, short: 5, long: 15 };
export type Mode = keyof typeof DEFAULTS;
export const MODES = Object.keys(DEFAULTS) as Mode[];
export const MODE_NAMES: Record<Mode, string> = { focus: "专注", short: "短休", long: "长休" };
export type Session = { durations: typeof DEFAULTS; timer: Timer };

export function formatTime(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  return `${String(minutes).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

export type Timer = Totals & {
  mode: Mode;
  durationMs: number;
  remainingMs: number;
  deadline: number | null;
  recoveredFrom?: number;
  paused?: boolean;
};

export function freshTimer(mode: Mode, minutes: number, { rounds, daily, history }: Totals = { rounds: 0 }): Timer {
  const durationMs = minutes * 60_000;
  return { mode, durationMs, remainingMs: durationMs, deadline: null, rounds, daily, history };
}

export function start(timer: Timer, now: number): Timer {
  return { ...timer, deadline: now + timer.remainingMs, recoveredFrom: undefined, paused: false };
}

export function isPaused(timer: Timer): boolean {
  // Older versions may only record the remaining time. Ignore malformed flags.
  return timer.deadline === null && timer.remainingMs > 0 &&
    (timer.paused === true || timer.remainingMs < timer.durationMs);
}

export function configure(timer: Timer, durations: Session["durations"]): Session {
  const idle = timer.deadline === null && timer.remainingMs > 0 && !isPaused(timer);
  return {
    durations,
    timer: idle ? freshTimer(timer.mode, durations[timer.mode], timer) : timer,
  };
}

export function advance(timer: Timer, now: number): Timer {
  if (timer.deadline === null) return timer;
  const remainingMs = Math.max(0, Math.min(timer.remainingMs, timer.deadline - now));
  if (remainingMs > 0) return { ...timer, remainingMs };
  const finished = { ...timer, remainingMs: 0, deadline: null, recoveredFrom: undefined };
  if (timer.mode !== "focus") return finished;

  // A tab can reopen days later. Credit the actual deadline and original duration.
  return { ...finished, ...creditFocus(timer, timer.deadline, timer.durationMs / 60_000) };
}

export function validMinutes(value: number) {
  return Number.isInteger(value) && value >= 1 && value <= 60;
}

export function validTimer(timer: Timer, now: number) {
  return timer && MODES.includes(timer.mode) &&
    Number.isInteger(timer.durationMs) && validMinutes(timer.durationMs / 60_000) &&
    Number.isInteger(timer.remainingMs) && timer.remainingMs >= 0 && timer.remainingMs <= timer.durationMs &&
    (timer.deadline === null || (timer.remainingMs > 0 && Number.isSafeInteger(timer.deadline) &&
      timer.deadline > 0 && timer.deadline <= now + timer.durationMs));
}

// Across documents the monotonic clock is gone. If the wall clock is now
// earlier than the last observation of this deadline, resume that remainder.
function recoverDeadline(timer: Timer, now: number, checkpoint?: string | null): Timer {
  if (!timer?.deadline || !checkpoint) return timer;
  try {
    const { deadline, seen } = JSON.parse(checkpoint);
    if (timer.deadline === deadline && Number.isSafeInteger(seen) &&
        now < seen && seen < deadline && validTimer(timer, seen)) {
      return { ...timer, deadline: now + (deadline - seen), recoveredFrom: deadline };
    }
  } catch {
    // A damaged checkpoint must never invalidate the session itself.
  }
  return timer;
}

export function restore(raw: string | null, checkpoint?: string | null, correct?: (timer: Timer) => Timer): Session {
  const initial = { durations: DEFAULTS, timer: freshTimer("focus", DEFAULTS.focus) };
  if (!raw) return initial;
  try {
    const { durations: saved, timer: original }: Session = JSON.parse(raw);
    // Recover independent settings and counts even if the active timer is damaged.
    const durations = { ...DEFAULTS };
    for (const mode of MODES) {
      if (validMinutes(saved?.[mode])) durations[mode] = saved[mode];
    }
    const totals = restoreTotals(original);
    const now = Date.now();
    // A live tab may know more elapsed time than the last saved checkpoint.
    // Reconcile before advance chooses the day to credit.
    const recovered = recoverDeadline(original, now, checkpoint);
    const timer = recovered && correct ? correct(recovered) : recovered;
    if (!validTimer(timer, now)) {
      return { durations, timer: freshTimer("focus", durations.focus, totals) };
    }
    return configure(advance({ ...timer, ...totals, paused: isPaused(timer) }, now), durations);
  } catch {
    return initial;
  }
}
