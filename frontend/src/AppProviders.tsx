import type { ReactNode } from 'react';
import { PrimeReactProvider } from 'primereact/api';
import { SettingsProvider } from './context/SettingsContext';
import { ToastProvider } from './context/ToastContext';
import { ThemeProvider } from './context/ThemeContext';

/**
 * Alle Provider der Anwendung an einer Stelle.
 *
 * Der PrimeReactProvider ist Pflicht: Ohne ihn ist der PrimeReact-Kontext undefined, und jede Komponente
 * mit Überlagerung (Dropdown, MultiSelect, Calendar, Menü …) wirft beim Scrollen mit offener Überlagerung
 * „Cannot read properties of undefined (reading 'hideOverlaysOnDocumentScrolling')“.
 */
export function AppProviders({ children }: { children: ReactNode }) {
  return (
    <PrimeReactProvider>
      <ThemeProvider>
        <ToastProvider>
          <SettingsProvider>{children}</SettingsProvider>
        </ToastProvider>
      </ThemeProvider>
    </PrimeReactProvider>
  );
}
