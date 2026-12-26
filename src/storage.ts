// Storage may be disabled by browser policy, or full. Keep the app usable in memory.
export function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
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
