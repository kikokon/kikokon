import { Button } from 'primereact/button';
import { Message } from 'primereact/message';
import type { OtherInstallation } from '../types';
import { openInstallation } from '../utils/installations';

/** Einstieg ohne Berechtigung hier, aber für andere Organisationen (TW-831). */
export function OrganisationChoice({ installations, forward, onRetry }: {
  installations: OtherInstallation[];
  /** Weiterleitung läuft, oder es gab schon eine hierher oder von hier. Dann geht es nicht automatisch weiter. */
  forward: '' | 'running' | 'arrived' | 'sent';
  onRetry: () => void;
}) {
  const forwarding = forward === 'running';
  const stopped = forward === 'arrived';
  const returned = forward === 'sent' && installations.length === 1;
  const target = installations[0].name;
  return (
    <main className="flex flex-column align-items-center justify-content-center gap-3 p-4 min-h-screen">
      <h1 className="text-xl m-0">{stopped ? 'Kein Zugang' : 'Organisation auswählen'}</h1>
      {stopped ? (
        <Message
          severity="warn"
          text="Du wurdest schon einmal weitergeleitet und hast auch hier keinen Zugang. Bitte wende dich an die Administration."
        />
      ) : (
        <p className="m-0 text-center" role={forwarding ? 'status' : undefined}>
          {forwarding
            ? `Du wirst zu „${target}“ weitergeleitet …`
            : `Für die Organisation dieser Installation bist du nicht berechtigt. ${returned
              ? `Du wurdest vor Kurzem schon zu „${target}“ weitergeleitet. Hast du dort auch keinen Zugang, wende dich an die Administration.`
              : 'Wähle, wo du arbeiten willst.'}`}
        </p>
      )}
      <ul className="list-none m-0 p-0 flex flex-column gap-2 w-full" style={{ maxWidth: '360px' }} aria-label="Deine Organisationen">
        {installations.map(({ name, url }) => (
          <li key={url}>
            <Button
              type="button"
              className="w-full tw-touch-target"
              outlined={stopped}
              icon="pi pi-building"
              label={returned ? `Weiter zu „${name}“` : name}
              onClick={() => openInstallation(url)}
            />
          </li>
        ))}
      </ul>
      {!forwarding && <Button type="button" text label="Erneut prüfen" icon="pi pi-refresh" onClick={onRetry} />}
    </main>
  );
}
