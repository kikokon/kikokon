import { useRef } from 'react';
import { Button } from 'primereact/button';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { Menu } from 'primereact/menu';
import { useUser } from '../context/UserContext';
import type { OtherInstallation } from '../types';
import { openInstallation, usableInstallations } from '../utils/installations';
import { hasUnsavedInput, skipBrowserQuestion } from '../utils/unsavedInput';

const DIALOG = 'organisation';
// Eigene Zeile: Neben Suche, Worker und Glocke wäre der Name auf Handy und schmalen Fenstern nicht lesbar.
const ROW = 'flex align-items-center bg-white border-bottom-1 surface-border px-2 sm:px-4 py-1';

/** Name der Organisation dieser Installation, mit Auswahl, wenn die Person auch für andere berechtigt ist (TW-831). */
export function OrganisationSwitcher() {
  const { session } = useUser();
  const menuRef = useRef<Menu>(null);
  const others = usableInstallations(session?.other_installations);
  const current = session?.organisation || (others.length > 0 ? 'Diese Installation' : '');
  if (session?.via !== 'proxy' || !current) return null;

  const name = (
    <span className="white-space-nowrap overflow-hidden text-overflow-ellipsis" style={{ maxWidth: 'min(65vw, 420px)' }} title={current}>
      {current}
    </span>
  );
  if (others.length === 0) {
    return (
      <div className={`${ROW} gap-2 text-sm font-semibold text-700`}>
        <i className="pi pi-building" aria-hidden="true" />
        <span className="tw-sr-only">Organisation:</span>
        {name}
      </div>
    );
  }

  const change = ({ name: target, url }: OtherInstallation) => {
    if (!hasUnsavedInput()) {
      openInstallation(url);
      return;
    }
    confirmDialog({
      tagKey: DIALOG,
      header: `Zu „${target}“ wechseln?`,
      message: 'Du hast vielleicht noch nicht gespeicherte Eingaben. Beim Wechsel gehen sie verloren.',
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Verwerfen und wechseln',
      rejectLabel: 'Hier bleiben',
      acceptClassName: 'p-button-danger',
      accept: () => {
        skipBrowserQuestion();
        openInstallation(url);
      },
    });
  };
  const items = [
    { label: `${current} (aktuell)`, icon: 'pi pi-check' },
    ...others.map((other) => ({ label: other.name, icon: 'pi pi-building', command: () => change(other) })),
  ];

  return (
    <div className={ROW}>
      <ConfirmDialog tagKey={DIALOG} />
      <Menu model={items} popup ref={menuRef} id="organisation-menu" />
      <Button
        type="button"
        size="small"
        text
        severity="secondary"
        className="tw-touch-target flex align-items-center gap-2 text-xs"
        aria-label={`Organisation wechseln, aktuell: ${current}`}
        aria-haspopup="menu"
        aria-controls="organisation-menu"
        onClick={(event) => menuRef.current?.toggle(event)}
      >
        <i className="pi pi-building" aria-hidden="true" />
        {name}
        <i className="pi pi-chevron-down text-xs" aria-hidden="true" />
      </Button>
    </div>
  );
}
