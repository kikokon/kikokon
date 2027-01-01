import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef } from 'react';
import { Toast } from 'primereact/toast';
import { reportClientLog } from '../utils/clientLog';

interface NotifyContextValue {
  error: (detail: string, summary?: string) => void;
  warn: (detail: string, summary?: string) => void;
  info: (detail: string, summary?: string) => void;
  success: (detail: string, summary?: string) => void;
}

const noop = () => {};

const ToastContext = createContext<NotifyContextValue>({
  error: noop,
  warn: noop,
  info: noop,
  success: noop,
});

export const ToastProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const toastRef = useRef<Toast>(null);

  const show = useCallback(
    (severity: 'error' | 'warn' | 'info' | 'success', summary: string, detail: string, life = 5500) => {
      toastRef.current?.show({ severity, summary, detail, life });
    },
    []
  );

  const value: NotifyContextValue = useMemo(
    () => ({
      error: (detail, summary = 'Fehler') => {
        show('error', summary, detail, 6500);
        reportClientLog('ERROR', summary && summary !== 'Fehler' ? `${summary}: ${detail}` : detail);
      },
      warn: (detail, summary = 'Hinweis') => {
        show('warn', summary, detail, 5500);
        reportClientLog('WARNING', summary && summary !== 'Hinweis' ? `${summary}: ${detail}` : detail);
      },
      info: (detail, summary = 'Information') => show('info', summary, detail, 4500),
      success: (detail, summary = 'Erfolgreich') => show('success', summary, detail, 4000),
    }),
    [show]
  );

  // Unbehandelte JS-Fehler landen ebenfalls im System-Log
  useEffect(() => {
    const onError = (event: ErrorEvent) => {
      reportClientLog('ERROR', `${event.message}${event.filename ? ` (${event.filename}:${event.lineno})` : ''}`, 'js-error');
    };
    const onRejection = (event: PromiseRejectionEvent) => {
      const reason = event.reason;
      reportClientLog('ERROR', reason instanceof Error ? reason.message : String(reason), 'unhandled-promise');
    };
    window.addEventListener('error', onError);
    window.addEventListener('unhandledrejection', onRejection);
    return () => {
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onRejection);
    };
  }, []);

  return (
    <ToastContext.Provider value={value}>
      <Toast ref={toastRef} position="top-right" />
      {children}
    </ToastContext.Provider>
  );
};

export function useNotify(): NotifyContextValue {
  return useContext(ToastContext);
}
