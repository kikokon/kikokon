import { useEffect, useMemo, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dropdown } from 'primereact/dropdown';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import type { Application, ApplicationDependency } from '../types';
import { MAP_EDGE_LIMIT, MAP_LEGEND, buildApplicationMap, nodeMetaForApplications } from '../utils/applicationMap';
import { MermaidDiagram } from './MermaidDiagram';

interface Props {
  /** Springt im Katalog zu dieser Anwendung */
  onOpenApplication?: (application: Application) => void;
}

/**
 * Abhängigkeitskarte: alle Anwendungen des Katalogs und ihre Abhängigkeiten als Diagramm.
 * Ein Pfeil zeigt von der Anwendung, die etwas braucht, zu der, die es liefert. Ein Klick stellt eine
 * Anwendung in den Mittelpunkt – dann bleibt nur, was sie braucht und was von ihr abhängt.
 */
export function ApplicationDependencyMap({ onOpenApplication }: Props) {
  const [applications, setApplications] = useState<Application[]>([]);
  const [dependencies, setDependencies] = useState<ApplicationDependency[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [focusId, setFocusId] = useState('');
  const [includeProposed, setIncludeProposed] = useState(false);
  const [includeUnconnected, setIncludeUnconnected] = useState(false);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.getApplications(), api.getAllApplicationDependencies()])
      .then(([apps, deps]) => {
        if (cancelled) return;
        setApplications(apps);
        setDependencies(deps);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err?.message || 'Die Abhängigkeitskarte konnte nicht geladen werden.');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const map = useMemo(
    () => buildApplicationMap(applications, dependencies, { includeProposed, includeUnconnected, focusId }),
    [applications, dependencies, includeProposed, includeUnconnected, focusId],
  );
  const nodes = useMemo(
    () => nodeMetaForApplications(map, applications, { focusId, onOpen: (id) => setFocusId(id) }),
    [map, applications, focusId],
  );
  const focusOptions = useMemo(
    () => [
      { label: 'Alle Anwendungen', value: '' },
      ...[...applications].sort((a, b) => a.name.localeCompare(b.name, 'de')).map((a) => ({ label: a.name, value: a.id })),
    ],
    [applications],
  );
  const focused = applications.find((a) => a.id === focusId) || null;
  const proposedCount = dependencies.filter((d) => d.status === 'PROPOSED').length;

  if (loading) return <Message severity="info" text="Abhängigkeitskarte wird geladen …" />;
  if (error) return <Message severity="error" text={error} />;

  return (
    <div className="flex flex-column gap-3" data-testid="application-dependency-map">
      <div className="flex flex-wrap align-items-center gap-3">
        <div className="flex align-items-center gap-2">
          <label htmlFor="map-focus" className="text-sm font-semibold">Im Mittelpunkt</label>
          <Dropdown
            inputId="map-focus"
            value={focusId}
            options={focusOptions}
            optionLabel="label"
            optionValue="value"
            onChange={(e) => setFocusId(e.value || '')}
            filter={applications.length > 8}
            style={{ minWidth: '16rem' }}
          />
        </div>
        <div className="flex align-items-center gap-2">
          <Checkbox inputId="map-proposed" checked={includeProposed} onChange={(e) => setIncludeProposed(Boolean(e.checked))} />
          <label htmlFor="map-proposed" className="text-sm">
            Vorschläge zeigen ({proposedCount})
          </label>
        </div>
        <div className="flex align-items-center gap-2">
          <Checkbox
            inputId="map-unconnected"
            checked={includeUnconnected}
            disabled={Boolean(focusId)}
            onChange={(e) => setIncludeUnconnected(Boolean(e.checked))}
          />
          <label htmlFor="map-unconnected" className="text-sm">
            Auch Anwendungen ohne Abhängigkeit
          </label>
        </div>
        {focused && onOpenApplication && (
          <Button
            type="button"
            size="small"
            outlined
            icon="pi pi-external-link"
            label={`„${focused.name}“ im Katalog öffnen`}
            onClick={() => onOpenApplication(focused)}
          />
        )}
      </div>

      <small className="text-600">
        {map.applicationCount} {map.applicationCount === 1 ? 'Anwendung' : 'Anwendungen'}, {map.dependencyCount}{' '}
        {map.dependencyCount === 1 ? 'Abhängigkeit' : 'Abhängigkeiten'}. Ein Pfeil zeigt von der Anwendung, die etwas braucht, zu der, die es
        liefert. Ein Klick auf eine Anwendung stellt sie in den Mittelpunkt.
        {focused ? ` Zu sehen ist, was „${focused.name}“ braucht, und was davon abhängt.` : ''}
      </small>

      {map.tooLarge && (
        <Message
          severity="warn"
          text={`Mehr als ${MAP_EDGE_LIMIT} Abhängigkeiten ergeben kein lesbares Bild. Bitte oben eine Anwendung in den Mittelpunkt stellen.`}
        />
      )}
      {!map.tooLarge && map.applicationCount === 0 && (
        <Message
          severity="info"
          text={
            dependencies.length
              ? 'Mit dieser Auswahl gibt es nichts zu zeichnen. Vorschläge einblenden oder Anwendungen ohne Abhängigkeit zeigen.'
              : 'Im Katalog ist noch keine Abhängigkeit hinterlegt. Über „Abhängigkeit hinzufügen“ entsteht die erste.'
          }
        />
      )}
      {!map.tooLarge && map.applicationCount > 0 && (
        <div style={{ overflow: 'auto' }}>
          <MermaidDiagram code={map.code} nodes={nodes} ariaLabel="Abhängigkeitskarte der Anwendungen" />
        </div>
      )}

      <div className="flex flex-wrap gap-3 text-xs" aria-label="Legende">
        <span className="text-600">Kritikalität:</span>
        {MAP_LEGEND.map((entry) => (
          <span key={entry.label} className="flex align-items-center gap-1">
            <span style={{ width: '0.9rem', height: '0.9rem', background: entry.fill, border: `2px solid ${entry.stroke}`, borderRadius: 3 }} />
            {entry.label}
          </span>
        ))}
        <span className="text-600">gestrichelt = vorgeschlagen, noch nicht bestätigt</span>
      </div>
    </div>
  );
}
