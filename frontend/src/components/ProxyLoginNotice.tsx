import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import type { AuthStatus } from '../types';
import { openSignInTab, reloadApp } from '../utils/leaveApp';

/** Hinweis über der Seite, auch über offenen Dialogen. Die Seite darunter behält ihre Eingaben. */
export function ProxyLoginExpired() {
  return (
    <div
      role="alert"
      className="fixed top-0 left-0 right-0 flex flex-wrap align-items-center justify-content-center gap-2 p-3 surface-card shadow-4 border-bottom-1 surface-border"
      style={{ zIndex: 10000 }}
    >
      <i className="pi pi-exclamation-triangle text-orange-500" aria-hidden="true" />
      <span>
        <strong>Deine Anmeldung ist abgelaufen.</strong> Deine Eingaben bleiben hier stehen. Melde dich in einem neuen Tab an,
        kehre hierher zurück und speichere dann.
      </span>
      <Button type="button" size="small" icon="pi pi-external-link" label="In neuem Tab anmelden" onClick={openSignInTab} />
      <Button type="button" size="small" text severity="secondary" label="Neu laden, Eingaben verwerfen" onClick={reloadApp} />
    </div>
  );
}

/** Nach neuer Anmeldung ist jemand anderes oder eine andere Rolle aktiv: nie still wechseln und nie still weiterschreiben. */
export function ProxyIdentityChanged({ previous, next, onAccept }: {
  previous: AuthStatus;
  next: AuthStatus;
  onAccept: () => void;
}) {
  const label = (status: AuthStatus) => `${status.display_name || status.username} (${status.role})`;
  return (
    <Dialog
      header="Deine Anmeldung hat sich geändert"
      visible
      modal
      closable={false}
      closeOnEscape={false}
      onHide={() => undefined}
      style={{ width: '460px', maxWidth: '94vw' }}
      footer={<Button type="button" label="Eingaben verwerfen und weiter" onClick={onAccept} />}
    >
      <p className="m-0">
        Bisher: {label(previous)}. Jetzt: {label(next)}. Beim Weiterarbeiten lädt die Seite neu, nicht gespeicherte Eingaben
        gehen dabei verloren. Um sie zu behalten, melde dich in einem anderen Tab wieder wie bisher an.
      </p>
    </Dialog>
  );
}
