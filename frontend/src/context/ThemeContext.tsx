import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { applyTheme, readStoredTheme, storeTheme, type ThemeMode } from '../utils/theme';
import { reportClientLog } from '../utils/clientLog';

interface ThemeContextValue {
  theme: ThemeMode;
  setTheme: (mode: ThemeMode) => void;
  toggleTheme: () => void;
}

const ThemeContext = createContext<ThemeContextValue>({ theme: 'light', setTheme: () => undefined, toggleTheme: () => undefined });

/** Heller oder dunkler Modus (TW-169). Die Wahl gilt je Browser und bleibt über das Neuladen hinweg. */
export const ThemeProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [theme, setThemeState] = useState<ThemeMode>(() => readStoredTheme());

  useEffect(() => {
    applyTheme(theme).catch((err: unknown) => {
      // Das dunkle Komponenten-Theme ließ sich nicht laden: Die Seite bleibt mit den eigenen dunklen Farben benutzbar
      reportClientLog('WARNING', `Dunkles Theme nicht geladen: ${(err as Error)?.message || err}`, 'theme');
    });
  }, [theme]);

  const setTheme = useCallback((mode: ThemeMode) => {
    storeTheme(mode);
    setThemeState(mode);
  }, []);
  const toggleTheme = useCallback(() => {
    setThemeState((prev) => {
      const next = prev === 'dark' ? 'light' : 'dark';
      storeTheme(next);
      return next;
    });
  }, []);

  const value = useMemo(() => ({ theme, setTheme, toggleTheme }), [theme, setTheme, toggleTheme]);
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
};

export function useTheme(): ThemeContextValue {
  return useContext(ThemeContext);
}
