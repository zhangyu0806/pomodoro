import { restoreTotals } from "./history";
import { advance, isPaused, MODES, validMinutes, validTimer, type Session } from "./session";

const FORMAT = "pomodoro-backup-v1";
export const MAX_BACKUP_BYTES = 16 * 1024;
export type Backup = { format: typeof FORMAT; createdAt: number; session: Session };
// Only the importing tab keeps this comparison. Never add it to a backup.
export type RestoreSnapshot = { value: string; lastStart?: string | null };
export type RestorePoint = { previous: Session; after: RestoreSnapshot };
export type RestoreResult = RestorePoint | "unavailable" | null;

// Project only timer fields. A portable snapshot never starts a second live timer.
export function createBackup({ durations, timer }: Session, createdAt = Date.now()): Backup {
  const current = advance(timer, createdAt);
  const { mode, durationMs, remainingMs } = current;
  const { focus, short, long } = durations;
  return {
    format: FORMAT, createdAt,
    session: {
      durations: { focus, short, long },
      timer: {
        mode, durationMs, remainingMs, deadline: null,
        paused: current.deadline !== null || isPaused(current),
        ...restoreTotals(current),
      },
    },
  };
}

// Reject a damaged file as a whole. Partial recovery is only for the browser's own save.
export async function readBackup(source: File | string): Promise<Backup | "unreadable" | null> {
  const pasted = typeof source === "string";
  if (pasted && source.length > MAX_BACKUP_BYTES) return null;
  let timeout: number | undefined;
  let text: string;
  try {
    const file = pasted ? new Blob([source]) : source;
    if (file.size > MAX_BACKUP_BYTES) return null;
    // A file provider may never reply. A paste already has a local copy.
    text = await Promise.race([
      file.text(),
      new Promise<never>((_, reject) => {
        timeout = window.setTimeout(reject, pasted ? 1_000 : 8_000);
      }),
    ]);
  } catch {
    if (!pasted) return "unreadable";
    // Construction can fail before Blob.size is available. Count bytes
    // before removing a possible BOM, just as we do for a file.
    if (new TextEncoder().encode(source).byteLength > MAX_BACKUP_BYTES) return null;
    text = source.replace(/^\uFEFF/, "");
  } finally {
    window.clearTimeout(timeout);
  }
  try {
    const { format, createdAt, session }: Backup = JSON.parse(text);
    if (format !== FORMAT || !Number.isSafeInteger(createdAt) || createdAt <= 0 ||
        !Number.isFinite(new Date(createdAt).getTime())) return null;
    const { durations, timer } = session;
    if (!MODES.every((mode) => validMinutes(durations[mode])) ||
        !validTimer(timer, createdAt) || timer.deadline !== null ||
        !Number.isSafeInteger(timer.rounds) || timer.rounds < 0 ||
        typeof timer.paused !== "boolean" || (timer.paused && timer.remainingMs === 0) ||
        (!timer.paused && timer.remainingMs > 0 &&
          (timer.remainingMs !== timer.durationMs || timer.durationMs !== durations[timer.mode] * 60_000)) ||
        (timer.history !== undefined && (!Array.isArray(timer.history) || !timer.daily))) return null;

    const backup = createBackup(session, createdAt);
    const clean = backup.session.timer;
    if ((timer.daily !== undefined && !clean.daily) ||
        (timer.history?.length ?? 0) !== (clean.history?.length ?? 0)) return null;
    return backup;
  } catch {
    return null;
  }
}
