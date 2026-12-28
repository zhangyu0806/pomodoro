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
  runId?: string;
  completedRun?: string;
  observedAt?: number;
  recoveredFrom?: number;
  paused?: boolean;
};

export function freshTimer(mode: Mode, minutes: number, { rounds, daily, history }: Totals = { rounds: 0 }): Timer {
  const durationMs = minutes * 60_000;
  return { mode, durationMs, remainingMs: durationMs, deadline: null, rounds, daily, history };
}

// A clock rollback can give two different starts the exact same deadline.
// Generate the marker once per action, outside React's state updater.
export function newRun(now: number) {
  const runId = Math.random().toString(36).slice(2);
  return (timer: Timer): Timer => ({
    ...timer, deadline: now + timer.remainingMs, runId, observedAt: now, recoveredFrom: undefined, paused: false,
  });
}

// Keep the original deadline across consecutive rollbacks. A manual start
// or resume always clears it, even when the duration and mode stay the same.
export function originalDeadline({ deadline, recoveredFrom }: Timer) {
  return deadline !== null && recoveredFrom !== undefined && Number.isSafeInteger(recoveredFrom) &&
    recoveredFrom > deadline ? recoveredFrom : deadline;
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
  const finished = {
    ...timer, remainingMs: 0, deadline: null, runId: undefined, observedAt: undefined, recoveredFrom: undefined,
    // A hidden tab can be discarded before anyone sees the result. Only
    // the browser save carries this marker, never a portable backup.
    completedRun: timer.runId || `legacy-${originalDeadline(timer)}`,
  };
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
  const deadline = timer?.deadline;
  if (!deadline) return timer;
  // The main save also records the start, resume or clock correction. A
  // separate checkpoint can fail to write or still refer to a previous run.
  let seen = now;
  const observe = (at?: number) => {
    if (at !== undefined && Number.isSafeInteger(at) && at > seen && at < deadline) seen = at;
  };
  // This observation was saved atomically with the timer, including a
  // corrected legacy timer which does not have a run ID yet.
  observe(timer.observedAt);
  if (checkpoint) {
    try {
      const point = JSON.parse(checkpoint);
      // Older windows sharing this save write only the deadline and seen time.
      if (point.deadline === deadline && (point.runId === undefined || point.runId === timer.runId)) {
        observe(point.seen);
      }
    } catch {
      // A damaged checkpoint must never invalidate the session itself.
    }
  }
  if (seen === now || !validTimer(timer, seen)) return timer;
  return { ...timer, deadline: now + (deadline - seen), observedAt: now, recoveredFrom: originalDeadline(timer) ?? deadline };
}

// Parse without applying a checkpoint or normalizing fields. The actual
// stored deadline is needed for comparisons. Only readSession validates it.
export function rawSession(raw: string): Session | null {
  try {
    const { durations, timer, observedAt, completedRun } = JSON.parse(raw);
    if (timer?.deadline && Number.isSafeInteger(observedAt)) timer.observedAt = observedAt;
    if (timer?.remainingMs === 0 && typeof completedRun === "string") timer.completedRun = completedRun;
    return { durations, timer };
  } catch {
    return null;
  }
}

// Validate and correct the stored round without crediting a missed deadline.
// A pending pause may still supersede this particular running timer.
export function readSession(raw: string | null, checkpoint?: string | null, correct?: (timer: Timer) => Timer): Session {
  const initial = { durations: DEFAULTS, timer: freshTimer("focus", DEFAULTS.focus) };
  if (!raw) return initial;
  try {
    const parsed = rawSession(raw);
    if (!parsed) return initial;
    const { durations: saved, timer: original } = parsed;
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
    return configure({ ...timer, ...totals, paused: isPaused(timer) }, durations);
  } catch {
    return initial;
  }
}
