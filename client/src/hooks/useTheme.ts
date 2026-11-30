import { useEffect, useState, useCallback, useRef } from 'react';

import { API_ROUTES } from '@/const';

const THEME_TYPES = {
  LIGHT: 'light',
  DARK: 'dark',
} as const;

type ThemeType = keyof typeof THEME_TYPES;

interface UseThemeResult {
  theme: ThemeType;
  toggleTheme: () => void;
}

const isThemeType = (value: unknown): value is ThemeType => value === 'LIGHT' || value === 'DARK';

export const useTheme = (enabled = true): UseThemeResult => {
  const [theme, setTheme] = useState<ThemeType>(() =>
    document.documentElement.getAttribute('data-theme') === 'dark' ? 'DARK' : 'LIGHT',
  );
  const themeRef = useRef<ThemeType>(theme);
  const userToggledRef = useRef(false);
  const patchAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!enabled) {
      return;
    }

    let cancelled = false;

    const loadPreferences = async () => {
      try {
        const response = await fetch(API_ROUTES.PREFERENCES, { method: 'GET' });
        if (!response.ok) {
          return;
        }
        const data = (await response.json()) as { theme?: unknown };
        if (!cancelled && !userToggledRef.current && isThemeType(data?.theme)) {
          themeRef.current = data.theme;
          setTheme(data.theme);
        }
      } catch {
        // Keep the startup theme if preferences are unavailable.
      }
    };

    loadPreferences();
    return () => {
      cancelled = true;
      patchAbortRef.current?.abort();
    };
  }, [enabled]);

  useEffect(() => {
    themeRef.current = theme;
    document.documentElement.setAttribute('data-theme', THEME_TYPES[theme]);
    try {
      // Cache presentation only so the loading screen can render before the backend starts.
      localStorage.setItem('theme', theme);
    } catch {
      // Server preferences remain available when browser storage is disabled.
    }
  }, [theme]);

  const toggleTheme = useCallback(() => {
    const nextTheme: ThemeType = themeRef.current === 'DARK' ? 'LIGHT' : 'DARK';
    userToggledRef.current = true;
    themeRef.current = nextTheme;
    setTheme(nextTheme);

    patchAbortRef.current?.abort();
    const controller = new AbortController();
    patchAbortRef.current = controller;

    void fetch(API_ROUTES.PREFERENCES, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ theme: nextTheme }),
      signal: controller.signal,
    }).catch(() => {
      // Optimistic toggle remains applied even if persistence request fails or is superseded.
    });
  }, []);

  return { theme, toggleTheme };
};
