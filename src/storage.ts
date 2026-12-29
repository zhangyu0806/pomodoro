export type SaveStatus = "saved" | "unavailable" | "temporary";
export const FILE_SYNC_MS = 4_000;

// Storage may be disabled by browser policy, or full. Keep the app usable in memory.
export function readStorage(key: string): string | null | undefined {
  try {
    return window.localStorage.getItem(key);
  } catch {
    // null means the key was removed. A failed read must not reset the timer.
    return undefined;
  }
}

export function writeStorage(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
    return true;
  } catch {
    // The current tab still owns its in-memory state.
    return false;
  }
}
