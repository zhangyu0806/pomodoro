import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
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
  const stored = useRef(value);

  const sync = useCallback(() => {
    const next = read();
    // A failed write should not undo the user's in-memory choice on focus.
    if (next === undefined || next === stored.current) return;
    stored.current = next;
    setValue(next);
  }, [read]);

  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === key || event.key === null) sync();
    };
    window.addEventListener("storage", onStorage);
    window.addEventListener("focus", sync);
    document.addEventListener("visibilitychange", sync);
    sync();
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("focus", sync);
      document.removeEventListener("visibilitychange", sync);
    };
  }, [key, sync]);

  // Only explicit changes should write back to other tabs.
  const save = useCallback((next: T) => {
    setValue(next);
    if (writeStorage(key, next)) stored.current = next;
  }, [key]);
  return [value, save, sync] as const;
}

export function usePreset() {
  const [preset, setPreset, syncPreset] = usePreference(PRESET_KEY, "warm", PRESETS);
  const [theme, setTheme, syncTheme] = usePreference(THEME_KEY, "light", THEMES);

  useLayoutEffect(() => {
    const root = document.documentElement;
    root.setAttribute("data-preset", preset);
    root.setAttribute("data-theme", theme);
  }, [preset, theme]);

  useEffect(() => {
    // A window returning from system settings can miss a media change. Only
    // override the native media rule while a fresh query and the old one differ.
    const query = "(prefers-contrast: more)";
    const media = window.matchMedia?.(query);
    if (!media?.addEventListener) return;
    const root = document.documentElement;
    function recheck() {
      const more = window.matchMedia(query).matches;
      if (more === media.matches) root.removeAttribute("data-contrast-override");
      else root.dataset.contrastOverride = more ? "more" : "normal";
    }
    media.addEventListener("change", recheck);
    window.addEventListener("focus", recheck, true);
    document.addEventListener("visibilitychange", recheck);
    return () => {
      media.removeEventListener("change", recheck);
      window.removeEventListener("focus", recheck, true);
      document.removeEventListener("visibilitychange", recheck);
      root.removeAttribute("data-contrast-override");
    };
  }, []);

  const toggleTheme = useCallback(() => {
    setTheme(theme === "light" ? "dark" : "light");
  }, [theme, setTheme]);

  const syncPreferences = useCallback(() => {
    syncPreset();
    syncTheme();
  }, [syncPreset, syncTheme]);

  return { preset, setPreset, theme, setTheme, toggleTheme, syncPreferences };
}
