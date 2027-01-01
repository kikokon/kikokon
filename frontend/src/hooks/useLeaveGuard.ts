import { useContext, useEffect, useRef } from 'react';
import { UNSAFE_NavigationContext } from 'react-router-dom';
import type { To } from 'react-router-dom';
import { withBase } from '../utils/basePath';

const pathOf = (to: To): string => (typeof to === 'string' ? to.split(/[?#]/)[0] : to.pathname) || window.location.pathname;

// Browser rufen popstate-Listener am Fenster in der Reihenfolge der Anmeldung auf. Dieser muss deshalb schon beim Laden
// des Moduls angemeldet sein: Käme der Router zuerst dran, wäre die Seite samt Eingaben schon weg.
let popStateGuard: ((event: PopStateEvent) => void) | null = null;
window.addEventListener('popstate', (event) => popStateGuard?.(event));

/**
 * Fragt nach, bevor ungespeicherte Eingaben durch Verlassen eines Seitenbereichs verloren gehen.
 * `useBlocker` gibt es nur mit einem Data Router; die App nutzt `BrowserRouter`. Darum fängt dieser Hook
 * Links und navigate() am Navigator ab, die Zurück-Taste über popstate und das Schließen über beforeunload.
 *
 * @param base Adressen unterhalb von `base` gelten nicht als Verlassen.
 * @param ask zeigt die Rückfrage und ruft `leave` auf, wenn verworfen werden soll.
 */
export function useLeaveGuard(active: boolean, base: string, ask: (leave: () => void) => void) {
  const { navigator } = useContext(UNSAFE_NavigationContext);
  const askRef = useRef(ask);
  askRef.current = ask;

  useEffect(() => {
    if (!active) return;
    // Navigator und Adresszeile enthalten den Unterpfad (TW-846)
    const root = withBase(base);
    const inside = (path: string) => path === root || path.startsWith(`${root}/`);
    let released = false;
    let restoring = false;
    let index: number | undefined = window.history.state?.idx;

    const { push, replace } = navigator;
    const guarded =
      (go: typeof push): typeof push =>
      (to, state, options) => {
        const run = () => go.call(navigator, to, state, options);
        if (released || inside(pathOf(to))) {
          run();
          index = window.history.state?.idx;
          return;
        }
        askRef.current(() => {
          released = true;
          run();
        });
      };
    const guardedPush = guarded(push);
    const guardedReplace = guarded(replace);
    navigator.push = guardedPush;
    navigator.replace = guardedReplace;

    const onPopState = (event: PopStateEvent) => {
      if (released) return;
      if (restoring) {
        restoring = false;
        event.stopImmediatePropagation();
        return;
      }
      const next: number | undefined = event.state?.idx;
      if (inside(window.location.pathname)) {
        index = next;
        return;
      }
      // Der Browser ist schon gewechselt: zurück auf die Einstellungen, dann nachfragen
      event.stopImmediatePropagation();
      const delta = next !== undefined && index !== undefined && next !== index ? next - index : -1;
      restoring = true;
      window.history.go(-delta);
      askRef.current(() => {
        released = true;
        window.history.go(delta);
      });
    };
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      if (!released) event.preventDefault();
    };
    popStateGuard = onPopState;
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => {
      if (navigator.push === guardedPush) navigator.push = push;
      if (navigator.replace === guardedReplace) navigator.replace = replace;
      if (popStateGuard === onPopState) popStateGuard = null;
      window.removeEventListener('beforeunload', onBeforeUnload);
    };
  }, [active, base, navigator]);
}
