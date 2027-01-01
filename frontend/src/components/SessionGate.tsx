import { useEffect, useLayoutEffect, useState, type ReactNode } from 'react';
import { Button } from 'primereact/button';
import { Message } from 'primereact/message';
import { api, ApiError, setProxyExpiredHandler, setSessionExpiredHandler } from '../api/client';
import { SettingsProvider } from '../context/SettingsContext';
import { UserProvider } from '../context/UserContext';
import type { AuthStatus } from '../types';
import { clearForwarded, forwardedState, forwardToInstallation, usableInstallations } from '../utils/installations';
import { isBridgeDenial, REQUEST_BLOCKED } from '../utils/blockedRequest';
import { reloadApp } from '../utils/leaveApp';
import { proxyLoginState } from '../utils/proxyLogin';
import { InitialSetupGate } from './InitialSetupGate';
import { OrganisationChoice } from './OrganisationChoice';
import { ProxyIdentityChanged, ProxyLoginExpired } from './ProxyLoginNotice';
import { WriteLoginGate } from './WriteLoginGate';

/** Kann der Server den Zugang gerade nicht prüfen (503), steht der Grund in der Fehlermeldung. */
const deniedStatus = (err: unknown): AuthStatus | null =>
  err instanceof ApiError && err.code === 'proxy_access_denied'
    ? {
        write_protection: true, forced_off: false, password_set: false,
        authenticated: false, username: '', via: '', access_denied: err.detail,
      }
    : null;

const NOT_VIA_LOGIN_SERVICE =
  'Du bist nicht angemeldet. Öffne KIKokon über den Anmeldedienst deiner Organisation.';

export function SessionGate({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [failed, setFailed] = useState(false);
  const [intercepted, setIntercepted] = useState(false);
  // Antwort eines Servers vor KIKokon (TW-848). Mit HTTP 200 oder 401 ist es eher dessen Anmeldeseite.
  const [blocked, setBlocked] = useState('');
  // Nur bei Anmeldung über den Proxy (TW-797): Die Seite bleibt eingehängt, damit Eingaben erhalten bleiben.
  const [proxyExpired, setProxyExpired] = useState(false);
  const [changed, setChanged] = useState<AuthStatus | null>(null);
  // Einstieg ohne Berechtigung hier (TW-831): Weiterleitung läuft, oder es gab schon eine hierher („arrived“) oder von hier („sent“)
  const [forward, setForward] = useState<'' | 'running' | 'arrived' | 'sent'>('');

  useEffect(() => {
    let active = true;
    api.getAuthStatus().then((next) => {
      if (!active) return;
      const others = next.access_denied ? usableInstallations(next.other_installations) : [];
      const previous = forwardedState();
      if (previous) setForward(previous);
      else if (others.length === 1) {
        setForward('running');
        forwardToInstallation(others[0].url);
      }
      setStatus(next);
    }).catch((err: unknown) => {
      if (!active) return;
      const denied = deniedStatus(err);
      if (denied) setStatus(denied);
      else {
        const reason = err instanceof ApiError && (err.code === REQUEST_BLOCKED ? ![200, 401].includes(err.status) : isBridgeDenial(err.detail));
        setBlocked(reason ? err.detail : '');
        setFailed(true);
        void proxyLoginState().then((state) => setIntercepted(state === 'intercepted'));
      }
    });
    return () => { active = false; };
  }, [failed]);

  useEffect(() => {
    if (!status?.authenticated || status.via !== 'proxy') return;
    clearForwarded();
    setForward('');
  }, [status]);

  useLayoutEffect(() => {
    if (!status?.authenticated) return;
    let active = true;
    const viaProxy = status.via === 'proxy';
    const replace = (next: AuthStatus) => {
      setProxyExpired(false);
      setChanged(null);
      setStatus(next);
    };
    const expire = (accessDenied = '') => {
      if (active) replace({
        ...status, authenticated: false, username: '', role: '', via: '', admin_username: '', access_denied: accessDenied,
        organisation: undefined, other_installations: undefined,
      });
    };
    const check = () => {
      if (document.hidden) return;
      api.getAuthStatus().then((next) => {
        if (!active) return;
        const differs = next.username !== status.username || next.role !== status.role;
        if (viaProxy && !next.access_denied) {
          const signedIn = next.authenticated && next.via === 'proxy';
          setProxyExpired(!signedIn);
          if (signedIn) setChanged(differs ? next : null);
        } else if (!next.authenticated || differs) {
          replace(next);
        }
      }).catch(() => undefined);
    };
    setSessionExpiredHandler(expire);
    if (viaProxy) {
      setProxyExpiredHandler(() => { if (active) setProxyExpired(true); });
      window.addEventListener('focus', check);
      // Zurück-Taste nach dem Abmelden: Der Browser zeigt sonst die alte Seite aus seinem Speicher.
      window.addEventListener('pageshow', check);
    }
    document.addEventListener('visibilitychange', check);
    const timer = window.setInterval(check, 60_000);
    return () => {
      active = false;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', check);
      setSessionExpiredHandler(null);
      if (viaProxy) {
        window.removeEventListener('focus', check);
        window.removeEventListener('pageshow', check);
        setProxyExpiredHandler(null);
      }
    };
  }, [status]);

  if (failed && intercepted) {
    return (
      <main className="flex flex-column align-items-center justify-content-center gap-3 p-4 min-h-screen">
        <Message severity="warn" text={blocked || 'Deine Anmeldung ist abgelaufen.'} />
        <Button label="Neu anmelden" icon="pi pi-refresh" onClick={reloadApp} />
      </main>
    );
  }
  if (failed) {
    return (
      <>
        {blocked && <Message severity="warn" text={blocked} />}
        <Button label="Anmeldestatus erneut abfragen" onClick={() => setFailed(false)} />
      </>
    );
  }
  if (!status) return <p role="status">Anmeldestatus wird geprüft …</p>;
  if (!status.authenticated) {
    const retry = () => {
      api.getAuthStatus().then((next) => {
        setForward((state) => (state === 'running' ? '' : state));
        setStatus(next);
      }).catch((err: unknown) => {
        const denied = deniedStatus(err);
        if (denied) setStatus(denied);
        else setFailed(true);
      });
    };
    if (status.access_denied) {
      const others = usableInstallations(status.other_installations);
      if (others.length > 0) {
        return (
          <OrganisationChoice
            installations={others}
            forward={forward}
            onRetry={retry}
          />
        );
      }
    }
    if (status.access_denied || status.strict_auth) {
      // Eine Passwort-Anmeldung hilft hier nicht: Der Proxy bestimmt den Benutzer.
      return (
        <main className="flex flex-column align-items-center justify-content-center gap-3 p-4 min-h-screen">
          <h1 className="text-xl m-0">Kein Zugang</h1>
          <Message severity="warn" text={status.access_denied || NOT_VIA_LOGIN_SERVICE} />
          <Button label="Erneut prüfen" icon="pi pi-refresh" onClick={retry} />
        </main>
      );
    }
    if (status.setup_required && !status.strict_auth && !status.forced_off) {
      return <InitialSetupGate initialStatus={status} onAuthenticated={setStatus} />;
    }
    return <WriteLoginGate guest={status} onAuthenticated={setStatus} />;
  }
  return (
    <UserProvider key={status.username + ':' + status.role} session={status}>
      <SettingsProvider session={status}>{children}</SettingsProvider>
      {proxyExpired && <ProxyLoginExpired />}
      {changed && !proxyExpired && (
        <ProxyIdentityChanged previous={status} next={changed} onAccept={() => { setChanged(null); setStatus(changed); }} />
      )}
    </UserProvider>
  );
}
