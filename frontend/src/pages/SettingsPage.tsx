import React, { useEffect, useMemo, useState } from 'react';
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { Button } from 'primereact/button';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { Dropdown } from 'primereact/dropdown';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { SETTINGS_LEVELS, areaUrl, defaultAreaUrl, searchSettings, visibleLevels } from '../components/settings/settingsAreas';
import type { SettingsArea, SettingsHit } from '../components/settings/settingsAreas';
import { SettingsFormProvider, useSettingsForm } from '../components/settings/settingsForm';
import { useLeaveGuard } from '../hooks/useLeaveGuard';

const DIALOG = 'settings';
const MAX_HITS = 8;
const formId = (area: SettingsArea) => `settings-form-${area.key}`;

const SettingsFrame: React.FC = () => {
  const { pathname, hash } = useLocation();
  const navigate = useNavigate();
  const {
    canManage, changedFields, feedback, save, saving, reset, resetting, loading, requestWorkers, showInstallations, showWorkerHost,
    workerDirty, setEditingWorker,
  } = useSettingsForm();
  const [query, setQuery] = useState('');
  const [opened, setOpened] = useState<string[]>([]);

  const levels = useMemo(() => visibleLevels(SETTINGS_LEVELS), []);
  const areas = useMemo(() => levels.flatMap((level) => level.areas), [levels]);
  const path = pathname.replace(/^\/settings\/?/, '').replace(/\/+$/, '');
  const active = areas.find((area) => area.path === path);
  const activeKey = active?.key;
  const isApplication = levels.some((level) => level.key === 'anwendung' && level.areas.some((area) => area.key === activeKey));
  const dirty = changedFields.length > 0;
  const isDirty = (area: SettingsArea) => area.fields.some((field) => changedFields.includes(field.name));
  const hits = useMemo(() => searchSettings(levels, query).filter((hit) =>
    (hit.elementId !== 'worker_host' || showWorkerHost)
    && (!['organisation_name', 'other_installations'].includes(hit.elementId ?? '') || showInstallations)
  ), [levels, query, showInstallations, showWorkerHost]);

  // Einmal geöffnete Bereiche bleiben eingehängt: Eingaben bleiben erhalten, Listen laden erst beim Öffnen.
  useEffect(() => {
    if (activeKey) setOpened((prev) => (prev.includes(activeKey) ? prev : [...prev, activeKey]));
    if (activeKey === 'worker' || activeKey === 'verbindungen') requestWorkers();
  }, [activeKey, requestWorkers]);

  const isOpen = Boolean(activeKey && opened.includes(activeKey));
  useEffect(() => {
    if (!isOpen || !hash) return;
    const target = document.getElementById(decodeURIComponent(hash.slice(1)));
    target?.scrollIntoView?.({ block: 'center' });
    target?.focus({ preventScroll: true });
  }, [hash, isOpen, activeKey]);

  // Wer den Bereich trotz Rückfrage verlässt, verwirft die Angaben zum Worker samt Token (TW-810).
  useEffect(() => {
    if (workerDirty && activeKey !== 'worker') setEditingWorker(undefined);
  }, [workerDirty, activeKey, setEditingWorker]);

  const workerArea = areas.find((area) => area.key === 'worker');
  useLeaveGuard(dirty || workerDirty, workerDirty && workerArea ? areaUrl(workerArea) : '/settings', (leave) =>
    confirmDialog({
      tagKey: DIALOG,
      header: workerDirty ? 'Ungespeicherte Angaben zum Worker' : 'Ungespeicherte Einstellungen',
      message: workerDirty
        ? 'Ihre Angaben zum Worker sind noch nicht gespeichert. Beim Verlassen gehen sie verloren.'
          + (dirty ? ' Wenn Sie die Einstellungen ganz verlassen, gilt das auch für die übrigen Änderungen.' : '')
        : 'Ihre Änderungen sind noch nicht gespeichert. Beim Verlassen gehen sie verloren.',
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Verwerfen und verlassen',
      rejectLabel: 'Hier bleiben',
      acceptClassName: 'p-button-danger',
      accept: leave,
    }),
  );

  if (!active) return <Navigate to={defaultAreaUrl(canManage)} replace />;

  const askReset = () =>
    confirmDialog({
      tagKey: DIALOG,
      header: 'Standardwerte wiederherstellen',
      message:
        'Alle Einstellungen der Anwendung werden in allen Bereichen auf die Standardwerte zurückgesetzt, auch Verbindungen und Worker-Profile. ' +
        'Ungespeicherte Eingaben gehen verloren. Rollenprofile und eigene Geräte bleiben unverändert.',
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Alles zurücksetzen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: () => void reset(),
    });

  const openHit = (hit: SettingsHit) => {
    setQuery('');
    navigate(`${areaUrl(hit.area)}${hit.elementId ? `#${hit.elementId}` : ''}`);
  };

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    void save();
  };

  return (
    <div className="tw-page p-2 sm:p-4" style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
      <ConfirmDialog tagKey={DIALOG} />
      <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '1rem' }}>
        <div>
          <div style={{ fontSize: '0.75rem', fontWeight: 700, color: '#0d9488', letterSpacing: '0.05em' }}>BETRIEB</div>
          <h1 style={{ margin: '0.2rem 0 0', fontSize: '1.45rem', fontWeight: 700, color: 'var(--text-color)' }}>Einstellungen</h1>
        </div>

        {isApplication &&
          (canManage ? (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.6rem', alignItems: 'center' }}>
              <Button
                type="button"
                label="Standardwerte"
                icon="pi pi-refresh"
                severity="secondary"
                outlined
                loading={resetting}
                disabled={loading || saving}
                onClick={askReset}
              />
              <Button
                type="submit"
                form={formId(active)}
                label="Änderungen speichern"
                icon="pi pi-check"
                loading={saving}
                disabled={loading || resetting || !dirty}
              />
            </div>
          ) : (
            <Tag value="Nur Lesen (ADMIN erforderlich)" severity="secondary" icon="pi pi-lock" />
          ))}
      </div>

      {feedback && <Message severity={feedback.severity} text={feedback.text} style={{ width: '100%' }} />}

      <div className="tw-settings">
        <div className="tw-settings-menu">
          <div role="search">
            <IconField iconPosition="left">
              <InputIcon className="pi pi-search" />
              <InputText
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape') setQuery('');
                  if (e.key === 'Enter' && hits[0]) openHit(hits[0]);
                }}
                placeholder="Einstellung suchen"
                aria-label="Einstellung suchen"
                className="w-full"
              />
            </IconField>
            {query.trim() && (
              <ul className="tw-settings-hits" aria-label="Suchergebnisse">
                {hits.slice(0, MAX_HITS).map((hit) => (
                  <li key={`${hit.area.key}-${hit.elementId ?? hit.label}`}>
                    <button type="button" onClick={() => openHit(hit)}>
                      <span>{hit.label}</span>
                      <small>{hit.level.label} › {hit.area.label}</small>
                    </button>
                  </li>
                ))}
                {hits.length === 0 && <li className="p-2 text-sm text-600">Keine Einstellung gefunden.</li>}
                {hits.length > MAX_HITS && (
                  <li className="p-2 text-sm text-600">{hits.length - MAX_HITS} weitere Treffer. Bitte genauer suchen.</li>
                )}
              </ul>
            )}
          </div>

          <div className="tw-settings-select">
            <label htmlFor="settings-area" className="block text-sm font-semibold mb-1">Bereich</label>
            <Dropdown
              inputId="settings-area"
              value={areaUrl(active)}
              options={levels.map((level) => ({
                label: level.label,
                items: level.areas.map((area) => ({
                  label: isDirty(area) ? `${area.label} (nicht gespeichert)` : area.label,
                  value: areaUrl(area),
                })),
              }))}
              optionLabel="label"
              optionValue="value"
              optionGroupLabel="label"
              optionGroupChildren="items"
              onChange={(e) => navigate(e.value)}
              className="w-full"
            />
          </div>

          <nav className="tw-settings-nav" aria-label="Bereiche der Einstellungen">
            {levels.map((level) => (
              <div key={level.key} role="group" aria-labelledby={`settings-level-${level.key}`}>
                <div id={`settings-level-${level.key}`} className="tw-settings-level">{level.label}</div>
                {level.areas.map((area) => (
                  <Link key={area.key} to={areaUrl(area)} aria-current={area === active ? 'page' : undefined}>
                    <i className={area.icon} aria-hidden="true" />
                    <span>{area.label}</span>
                    {isDirty(area) && <span className="tw-settings-dirty" role="img" aria-label="nicht gespeichert" title="nicht gespeichert" />}
                  </Link>
                ))}
              </div>
            ))}
          </nav>
        </div>

        <div style={{ minWidth: 0 }}>
          {areas
            .filter((area) => area === active || opened.includes(area.key))
            .map((area) => {
              const content = (
                <div className="tw-settings-cards">
                  <h2 className="m-0">{area.label}</h2>
                  <area.Component />
                </div>
              );
              return (
                <section key={area.key} hidden={area !== active} aria-label={area.label} data-testid={`settings-area-${area.key}`}>
                  {area.fields.length > 0 ? (
                    <form id={formId(area)} onSubmit={submit}>{content}</form>
                  ) : (
                    <>
                      {/* Bereiche ohne eigene Felder: „Änderungen speichern“ gilt trotzdem für die anderen Bereiche */}
                      <form id={formId(area)} onSubmit={submit} />
                      {content}
                    </>
                  )}
                </section>
              );
            })}
        </div>
      </div>
    </div>
  );
};

/** Rahmen der Einstellungen: Untermenü, Suche und Speichern. Die Bereiche stehen in components/settings/. */
export const SettingsPage: React.FC = () => (
  <SettingsFormProvider>
    <SettingsFrame />
  </SettingsFormProvider>
);
