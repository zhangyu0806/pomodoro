import { useCallback, useEffect, useLayoutEffect, useState } from "react";
import { readStorage, writeStorage } from "../storage";

export const PRESETS = ["editorial", "brutalist", "warm", "dark"] as const;
export const THEMES = ["light", "dark"] as const;

export type Preset = (typeof PRESETS)[number];
export type Theme = (typeof THEMES)[number];

const PRESET_KEY = "dl-preset";
const THEME_KEY = "dl-theme";

function usePreference<T extends string>(key: string, fallback: T, allowed: readonly T[]) {
  const read = useCallback(() => {
    const value = readStorage(key) as T | null | undefined;
    if (value === undefined) return undefined;
    return value && allowed.includes(value) ? value : fallback;
  }, [key, fallback, allowed]);
  const [value, setValue] = useState(() => read() ?? fallback);

  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key !== key && event.key !== null) return;
      const next = read();
      if (next !== undefined) setValue(next);
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, [key, read]);

  // Only explicit changes should write back to other tabs.
  const save = useCallback((next: T) => {
    setValue(next);
    writeStorage(key, next);
  }, [key]);
  return [value, save] as const;
}

export function usePreset() {
  const [preset, setPreset] = usePreference(PRESET_KEY, "warm", PRESETS);
  const [theme, setTheme] = usePreference(THEME_KEY, "light", THEMES);

  useLayoutEffect(() => {
    const root = document.documentElement;
    root.setAttribute("data-preset", preset);
    root.setAttribute("data-theme", theme);
  }, [preset, theme]);

  const toggleTheme = useCallback(() => {
    setTheme(theme === "light" ? "dark" : "light");
  }, [theme, setTheme]);

  return { preset, setPreset, theme, setTheme, toggleTheme };
}
