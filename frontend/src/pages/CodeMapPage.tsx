import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { ProgressSpinner } from 'primereact/progressspinner';
import { Sidebar } from 'primereact/sidebar';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useActiveProject } from '../context/ProjectContext';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import type { CodeMapHeat, CodeMapRoom, ProjectCodeMap } from '../types';

type RoomFilterMode = 'ALL' | 'SITES' | 'ACTIVE' | 'HOTSPOTS';

const HEAT_META: Record<
  CodeMapHeat,
  {
    badge: string;
    severity: 'danger' | 'warning' | 'info' | 'secondary' | 'success';
    borderColor: string;
    bgColor: string;
    icon: string;
  }
> = {
  HOTSPOT: {
    badge: 'Hotspot (Überschneidung)',
    severity: 'danger',
    borderColor: '#dc2626',
    bgColor: 'var(--red-50)',
    icon: 'pi pi-exclamation-triangle',
  },
  ACTIVE_AI: {
    badge: 'KI arbeitet live',
    severity: 'info',
    borderColor: '#6142C4',
    bgColor: 'var(--purple-50)',
    icon: 'pi pi-sparkles',
  },
  ACTIVE: {
    badge: 'Aktive Baustelle',
    severity: 'warning',
    borderColor: '#d97706',
    bgColor: 'var(--yellow-50)',
    icon: 'pi pi-wrench',
  },
  PLANNED: {
    badge: 'Geplant (Berührungsfläche)',
    severity: 'info',
    borderColor: '#0284c7',
    bgColor: 'var(--blue-50)',
    icon: 'pi pi-compass',
  },
  QUIET: {
    badge: 'Ruhig',
    severity: 'secondary',
    borderColor: 'var(--surface-border)',
    bgColor: 'var(--surface-card)',
    icon: 'pi pi-box',
  },
};

function formatBytes(bytes: number): string {
  if (bytes <= 0) return '–';
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(1).replace('.', ',')} KB`;
  return `${(kb / 1024).toFixed(2).replace('.', ',')} MB`;
}

function formatScanTime(iso: string | null): string {
  if (!iso) return 'Noch nicht gescannt';
  try {
    return new Date(iso).toLocaleString('de-DE', {
      day: '2-digit',
      month: '2-digit',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

export const CodeMapPage: React.FC = () => {
  const navigate = useNavigate();
  const notify = useNotify();
  const { settings } = useSettings();
  const { projects, activeProjectId, setActiveProjectId } = useActiveProject();

  const effectiveProjectId = useMemo(() => {
    if (activeProjectId) return activeProjectId;
    const withRepo = projects.find((p) => Boolean(p.repo_path || p.git_url));
    return withRepo?.id || projects[0]?.id || null;
  }, [activeProjectId, projects]);

  const [codeMap, setCodeMap] = useState<ProjectCodeMap | null>(null);
  const [loading, setLoading] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [filterMode, setFilterMode] = useState<RoomFilterMode>('ALL');
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedRoomKey, setSelectedRoomKey] = useState<string | null>(null);
  const [drawerFileSearch, setDrawerFileSearch] = useState('');

  const loadCodeMap = useCallback(
    async (silent = false) => {
      if (!effectiveProjectId) {
        setCodeMap(null);
        return;
      }
      if (!silent) setLoading(true);
      try {
        const data = await api.getProjectCodeMap(effectiveProjectId);
        setCodeMap(data);
        setLoadError('');
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'Code-Karte konnte nicht geladen werden.';
        setLoadError(msg);
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [effectiveProjectId]
  );

  useEffect(() => {
    void loadCodeMap(false);
  }, [loadCodeMap]);

  // Live-Overlay automatisch im UI-Polling-Intervall nachladen
  useEffect(() => {
    if (!effectiveProjectId) return undefined;
    const sec = Math.max(10, settings.ui_polling_seconds || 30);
    const timer = window.setInterval(() => {
      void loadCodeMap(true);
    }, sec * 1000);
    return () => window.clearInterval(timer);
  }, [effectiveProjectId, settings.ui_polling_seconds, loadCodeMap]);

  const handleScan = async (autoWake = false) => {
    if (!effectiveProjectId) return;
    setScanning(true);
    try {
      const updated = await api.scanProjectCodeMap(effectiveProjectId, autoWake);
      setCodeMap(updated);
      if (updated.scan_result?.success) {
        notify.success(updated.scan_result.message, 'Grundriss aktualisiert');
      } else {
        notify.warn(
          updated.scan_result?.message || 'Grundriss konnte nicht aktualisiert werden.',
          'Grundriss-Scan'
        );
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Grundriss-Scan fehlgeschlagen.';
      notify.error(msg, 'Grundriss-Scan');
    } finally {
      setScanning(false);
    }
  };

  const filteredWings = useMemo(() => {
    if (!codeMap) return [];
    const q = searchQuery.trim().toLowerCase();
    return codeMap.wings
      .map((wing) => {
        const rooms = wing.rooms.filter((room) => {
          if (filterMode === 'HOTSPOTS' && room.heat !== 'HOTSPOT') return false;
          if (filterMode === 'ACTIVE' && room.heat !== 'HOTSPOT' && room.heat !== 'ACTIVE_AI' && room.heat !== 'ACTIVE') {
            return false;
          }
          if (filterMode === 'SITES' && room.heat === 'QUIET') return false;
          if (!q) return true;
          if (room.label.toLowerCase().includes(q) || room.key.toLowerCase().includes(q)) return true;
          if (
            room.active_tasks.some(
              (t) => t.task_key.toLowerCase().includes(q) || t.title.toLowerCase().includes(q)
            )
          ) {
            return true;
          }
          if (
            room.planned_tasks.some(
              (t) => t.task_key.toLowerCase().includes(q) || t.title.toLowerCase().includes(q)
            )
          ) {
            return true;
          }
          return room.files.some((f) => f.path.toLowerCase().includes(q));
        });
        return { ...wing, rooms };
      })
      .filter((wing) => wing.rooms.length > 0);
  }, [codeMap, filterMode, searchQuery]);

  const selectedRoom: CodeMapRoom | null = useMemo(() => {
    if (!codeMap || !selectedRoomKey) return null;
    for (const w of codeMap.wings) {
      const found = w.rooms.find((r) => r.key === selectedRoomKey);
      if (found) return found;
    }
    return null;
  }, [codeMap, selectedRoomKey]);

  const visibleDrawerFiles = useMemo(() => {
    if (!selectedRoom) return [];
    const q = drawerFileSearch.trim().toLowerCase();
    if (!q) return selectedRoom.files;
    return selectedRoom.files.filter(
      (f) =>
        f.path.toLowerCase().includes(q) ||
        f.active_task_keys.some((k) => k.toLowerCase().includes(q)) ||
        f.planned_task_keys.some((k) => k.toLowerCase().includes(q))
    );
  }, [selectedRoom, drawerFileSearch]);

  const openRoomDrawer = (roomKey: string) => {
    setSelectedRoomKey(roomKey);
    setDrawerFileSearch('');
  };

  if (projects.length === 0) {
    return (
      <div className="p-4">
        <Message severity="info" className="w-full" text="Noch kein Projekt vorhanden. Lege zuerst unter Projekte ein Projekt an." />
      </div>
    );
  }

  return (
    <div className="flex flex-column gap-3 pb-4">
      {/* Kopfbereich & Projekt-Auswahl */}
      <div className="surface-card border-1 surface-border border-round p-3 flex flex-column gap-3">
        <div className="flex flex-wrap align-items-center justify-content-between gap-3">
          <div className="flex flex-column gap-1">
            <div className="flex align-items-center gap-2">
              <i className="pi pi-map text-xl text-primary" />
              <h2 className="m-0 text-xl font-bold text-900">
                Floorplan-Code-Karte{codeMap ? ` · ${codeMap.project_name}` : ''}
              </h2>
            </div>
            <span className="text-xs text-600">
              Live-Grundriss des Repositorys: zeigt Module als Räume, aktive Tasks & KI-Läufe, geplante Berührungsflächen und Überschneidungs-Hotspots.
            </span>
          </div>

          <div className="flex flex-wrap align-items-center gap-2">
            <Dropdown
              aria-label="Projekt für Code-Karte wählen"
              value={effectiveProjectId}
              options={projects.map((p) => ({ label: p.name, value: p.id }))}
              onChange={(e) => setActiveProjectId(e.value)}
              placeholder="Projekt wählen"
              className="p-inputtext-sm"
              style={{ minWidth: '210px' }}
            />
            <Button
              type="button"
              size="small"
              outlined
              icon="pi pi-refresh"
              label="Grundriss aktualisieren"
              loading={scanning}
              onClick={() => void handleScan(false)}
              tooltip="Aktualisiert den Dateibaum über den Worker oder den Git-Server und speichert ihn am Projekt"
            />
            {codeMap?.scan_result?.worker_sleeping && !codeMap.scan_result.success && (
              <Button
                type="button"
                size="small"
                severity="warning"
                icon="pi pi-bolt"
                label="Worker aufwecken & scannen"
                loading={scanning}
                onClick={() => void handleScan(true)}
              />
            )}
          </div>
        </div>

        {/* Grundriss-Metadaten */}
        {codeMap && (
          <div className="flex flex-wrap align-items-center justify-content-between gap-2 pt-2 border-top-1 surface-border text-xs text-600">
            <div className="flex flex-wrap align-items-center gap-2">
              <span>
                <strong>Grundriss-Stand:</strong> {formatScanTime(codeMap.cache.scanned_at)}
              </span>
              {codeMap.cache.commit_sha && (
                <Tag
                  value={`${codeMap.cache.base_branch} @ ${codeMap.cache.commit_sha.slice(0, 7)}`}
                  severity="secondary"
                  className="font-mono text-xs"
                />
              )}
              <Tag
                value={
                  codeMap.cache.source === 'worker'
                    ? 'Quelle: Worker'
                    : codeMap.cache.source === 'forgejo'
                      ? 'Quelle: Forgejo'
                      : codeMap.cache.source === 'github'
                      ? 'Quelle: GitHub'
                      : codeMap.cache.source === 'tasks_fallback'
                        ? 'Vorschau aus Task-Berührungsflächen'
                        : 'Noch kein Scan'
                }
                severity={codeMap.cache.has_scan ? 'success' : 'warning'}
                className="text-xs"
              />
              {codeMap.cache.truncated && (
                <Tag value="Dateiliste gekürzt (Max-Limit)" severity="warning" className="text-xs" />
              )}
            </div>

            {/* Farb-Legende */}
            <div className="flex flex-wrap align-items-center gap-2">
              {(['HOTSPOT', 'ACTIVE_AI', 'ACTIVE', 'PLANNED', 'QUIET'] as CodeMapHeat[]).map((h) => (
                <span key={h} className="inline-flex align-items-center gap-1">
                  <span
                    style={{
                      display: 'inline-block',
                      width: '10px',
                      height: '10px',
                      borderRadius: '2px',
                      backgroundColor: HEAT_META[h].bgColor,
                      border: `2px solid ${HEAT_META[h].borderColor}`,
                    }}
                  />
                  <span>{HEAT_META[h].badge}</span>
                </span>
              ))}
            </div>
          </div>
        )}
      </div>

      {loadError && <Message severity="error" className="w-full" text={loadError} />}

      {codeMap && !codeMap.cache.has_scan && (
        <Message
          severity="info"
          className="w-full"
          text={
            codeMap.has_repo_path || codeMap.has_git_url
              ? 'Der vollständige Repo-Dateibaum wurde für dieses Projekt noch nicht gescannt. Klicke oben auf „Grundriss aktualisieren“ – bis dahin werden bereits bekannte Dateien aus den Task-Berührungsflächen angezeigt.'
              : 'An diesem Projekt ist noch kein Repo-Pfad (Worker) oder Git-Repository hinterlegt. Bitte in den Projekteinstellungen ergänzen.'
          }
        />
      )}

      {/* KPI-Leiste */}
      {codeMap && (
        <div className="grid">
          <div className="col-6 md:col-3">
            <div className="surface-card border-1 surface-border border-round p-3 h-full">
              <div className="text-xs uppercase font-bold text-500">Räume & Dateien</div>
              <div className="text-2xl font-bold text-900 mt-1">{codeMap.summary.rooms_count} Räume</div>
              <div className="text-xs text-600 mt-1">
                {codeMap.summary.wings_count} Bereiche · {codeMap.summary.total_files} Dateien
              </div>
            </div>
          </div>
          <div className="col-6 md:col-3">
            <div className="surface-card border-1 surface-border border-round p-3 h-full">
              <div className="text-xs uppercase font-bold text-500">Aktive Baustellen</div>
              <div className="text-2xl font-bold text-orange-700 mt-1">
                {codeMap.summary.active_tasks_count} Task(s)
              </div>
              <div className="text-xs text-600 mt-1">
                {codeMap.summary.running_ai_count > 0
                  ? `${codeMap.summary.running_ai_count} aktiver KI-Lauf`
                  : 'Kein laufender KI-Prozess'}
              </div>
            </div>
          </div>
          <div className="col-6 md:col-3">
            <div className="surface-card border-1 surface-border border-round p-3 h-full">
              <div className="text-xs uppercase font-bold text-500">Geplante Berührung</div>
              <div className="text-2xl font-bold text-blue-700 mt-1">
                {codeMap.summary.planned_tasks_count} Task(s)
              </div>
              <div className="text-xs text-600 mt-1">In To Do / Schärfung analysiert</div>
            </div>
          </div>
          <div className="col-6 md:col-3">
            <div className="surface-card border-1 surface-border border-round p-3 h-full">
              <div className="text-xs uppercase font-bold text-500">Überschneidungs-Hotspots</div>
              <div
                className={`text-2xl font-bold mt-1 ${
                  codeMap.summary.hotspot_rooms_count > 0 ? 'text-red-700' : 'text-green-700'
                }`}
              >
                {codeMap.summary.hotspot_rooms_count} Raum / {codeMap.summary.hotspot_files_count} Datei(en)
              </div>
              <div className="text-xs text-600 mt-1">
                {codeMap.summary.hotspot_rooms_count > 0
                  ? 'Mehrere Tasks am selben Modul'
                  : 'Keine Kollisionen erkannt'}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Filter-Pills & Suche */}
      {codeMap && (
        <div className="flex flex-wrap align-items-center justify-content-between gap-2">
          <div className="flex flex-wrap gap-2">
            {(
              [
                { id: 'ALL', label: `Alle Räume (${codeMap.summary.rooms_count})` },
                { id: 'SITES', label: 'Alle Baustellen (Aktiv + Geplant)' },
                { id: 'ACTIVE', label: 'Nur aktive Baustellen' },
                { id: 'HOTSPOTS', label: `Nur Hotspots (${codeMap.summary.hotspot_rooms_count})` },
              ] as Array<{ id: RoomFilterMode; label: string }>
            ).map((pill) => (
              <Button
                key={pill.id}
                type="button"
                size="small"
                outlined={filterMode === pill.id}
                text={filterMode !== pill.id}
                severity={pill.id === 'HOTSPOTS' && codeMap.summary.hotspot_rooms_count > 0 ? 'danger' : undefined}
                label={pill.label}
                onClick={() => setFilterMode(pill.id)}
              />
            ))}
          </div>

          <InputText
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Raum, Datei oder TW-Nummer suchen..."
            className="p-inputtext-sm"
            style={{ minWidth: '260px' }}
          />
        </div>
      )}

      {/* Grundriss (Flügel -> Räume) */}
      {loading ? (
        <div className="flex align-items-center gap-2 p-4 text-600">
          <ProgressSpinner style={{ width: '24px', height: '24px' }} strokeWidth="6" />
          <span>Lade Floorplan-Code-Karte…</span>
        </div>
      ) : codeMap && filteredWings.length === 0 ? (
        <div className="surface-card border-1 surface-border border-round p-4 text-center text-600 text-sm">
          Keine Räume für den gewählten Filter gefunden.
        </div>
      ) : (
        <div className="flex flex-column gap-3">
          {filteredWings.map((wing) => (
            <section
              key={wing.key}
              aria-label={wing.label}
              className="surface-card border-2 surface-border border-round p-3 flex flex-column gap-3"
              style={{ backgroundColor: 'var(--surface-50)' }}
            >
              <div className="flex flex-wrap align-items-center justify-content-between gap-2 border-bottom-1 surface-border pb-2">
                <div className="flex align-items-center gap-2">
                  <i className="pi pi-building text-primary" />
                  <span className="font-bold text-sm uppercase text-800">{wing.label}</span>
                </div>
                <span className="text-xs text-600 font-mono">
                  {wing.rooms.length} Raum/Räume · {wing.files_count} Dateien
                </span>
              </div>

              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(250px, 1fr))',
                  gap: '0.75rem',
                }}
              >
                {wing.rooms.map((room) => {
                  const meta = HEAT_META[room.heat];
                  return (
                    <button
                      key={room.key}
                      type="button"
                      onClick={() => openRoomDrawer(room.key)}
                      className="text-left p-3 border-round cursor-pointer flex flex-column justify-content-between gap-2 transition-all"
                      style={{
                        backgroundColor: meta.bgColor,
                        border: `2px ${room.heat === 'PLANNED' ? 'dashed' : 'solid'} ${meta.borderColor}`,
                        minHeight: '132px',
                      }}
                    >
                      <div className="flex flex-column gap-1 w-full">
                        <div className="flex align-items-start justify-content-between gap-2">
                          <span className="font-bold text-sm text-900">{room.label}</span>
                          <i className={`${meta.icon} text-sm`} style={{ color: meta.borderColor }} />
                        </div>
                        <code className="text-xs text-600 font-mono" style={{ overflowWrap: 'anywhere' }}>{room.key}</code>
                      </div>

                      <div className="flex flex-column gap-1.5 w-full">
                        {room.hotspot_files.length > 0 && (
                          <div className="text-xs font-semibold text-red-700">
                            🔥 {room.hotspot_files.length} kollidierende Datei(en)
                          </div>
                        )}

                        {room.active_tasks.length > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {room.active_tasks.slice(0, 4).map((t) => (
                              <Tag
                                key={t.id}
                                value={`${t.has_running_ai ? '🤖 ' : ''}${t.task_key || t.title.slice(0, 16)}`}
                                severity={t.has_running_ai ? 'info' : 'warning'}
                                className="text-xs font-mono"
                              />
                            ))}
                            {room.active_tasks.length > 4 && (
                              <span className="text-xs text-600">+{room.active_tasks.length - 4}</span>
                            )}
                          </div>
                        )}

                        {room.planned_tasks.length > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {room.planned_tasks.slice(0, 3).map((t) => (
                              <Tag
                                key={t.id}
                                value={`Geplant: ${t.task_key || t.title.slice(0, 14)}`}
                                severity="secondary"
                                className="text-xs font-mono"
                              />
                            ))}
                            {room.planned_tasks.length > 3 && (
                              <span className="text-xs text-600">+{room.planned_tasks.length - 3}</span>
                            )}
                          </div>
                        )}

                        <div className="flex align-items-center justify-content-between text-xs text-600 pt-1 border-top-1 surface-border">
                          <span>{room.file_count} Datei(en)</span>
                          <span>{formatBytes(room.total_bytes)}</span>
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}

      {/* Detail-Drawer pro Raum */}
      <Sidebar
        visible={Boolean(selectedRoom)}
        position="right"
        onHide={() => setSelectedRoomKey(null)}
        style={{ width: 'min(94vw, 580px)' }}
        header={
          selectedRoom ? (
            <div className="flex flex-column gap-1">
              <div className="flex align-items-center gap-2">
                <span className="font-bold text-base text-900">{selectedRoom.label}</span>
                <Tag
                  value={HEAT_META[selectedRoom.heat].badge}
                  severity={HEAT_META[selectedRoom.heat].severity}
                  className="text-xs"
                />
              </div>
              <code className="text-xs text-600 font-mono" style={{ overflowWrap: 'anywhere' }}>
                {selectedRoom.wing_label} · {selectedRoom.key} ({selectedRoom.file_count} Dateien,{' '}
                {formatBytes(selectedRoom.total_bytes)})
              </code>
            </div>
          ) : null
        }
      >
        {selectedRoom && (
          <div className="flex flex-column gap-3 pt-2">
            {/* Überschneidungs-Hotspots */}
            {selectedRoom.hotspot_files.length > 0 && (
              <div className="p-3 border-round bg-red-50 border-1 border-red-200 flex flex-column gap-2">
                <div className="font-bold text-sm text-red-900">
                  <i className="pi pi-exclamation-triangle mr-2" />
                  Überschneidungs-Hotspots in diesem Raum ({selectedRoom.hotspot_files.length})
                </div>
                {selectedRoom.hotspot_files.map((hf) => (
                  <div key={hf.path} className="text-xs text-red-900 flex flex-column gap-1">
                    <code className="font-mono font-semibold" style={{ overflowWrap: 'anywhere' }}>{hf.path}</code>
                    <span>Betroffene Tasks: {hf.task_keys.join(', ')}</span>
                  </div>
                ))}
              </div>
            )}

            {/* Aktive Baustellen */}
            {selectedRoom.active_tasks.length > 0 && (
              <div className="flex flex-column gap-2">
                <div className="text-xs font-bold uppercase text-700">
                  Aktive Baustellen ({selectedRoom.active_tasks.length})
                </div>
                {selectedRoom.active_tasks.map((t) => (
                  <div
                    key={t.id}
                    className="p-2 border-round surface-50 border-1 surface-border flex flex-column gap-1 text-sm"
                  >
                    <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                      <div className="flex flex-wrap align-items-center gap-1.5">
                        <strong className="font-mono">{t.task_key}</strong>
                        <span>{t.title}</span>
                      </div>
                      <Button
                        type="button"
                        size="small"
                        text
                        icon="pi pi-external-link"
                        label="Zum Board"
                        onClick={() => navigate(`/tasks?search=${encodeURIComponent(t.task_key || t.title)}`)}
                      />
                    </div>
                    <div className="flex flex-wrap gap-1">
                      <Tag value={t.status} severity="warning" className="text-xs" />
                      {t.has_running_ai && <Tag value="KI arbeitet live" severity="info" className="text-xs" />}
                      {t.release_version && (
                        <Tag value={`Release ${t.release_version}`} severity="secondary" className="text-xs" />
                      )}
                    </div>
                    <div className="text-xs text-600 font-mono">
                      Berührt: {t.touched_files_in_room.join(', ')}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {/* Geplante Berührungsflächen */}
            {selectedRoom.planned_tasks.length > 0 && (
              <div className="flex flex-column gap-2">
                <div className="text-xs font-bold uppercase text-700">
                  Geplante Tasks mit Berührungsfläche ({selectedRoom.planned_tasks.length})
                </div>
                {selectedRoom.planned_tasks.map((t) => (
                  <div
                    key={t.id}
                    className="p-2 border-round surface-50 border-1 surface-border flex flex-column gap-1 text-sm"
                  >
                    <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                      <div>
                        <strong className="font-mono mr-2">{t.task_key}</strong>
                        <span>{t.title}</span>
                      </div>
                      <Button
                        type="button"
                        size="small"
                        text
                        icon="pi pi-external-link"
                        label="Zum Board"
                        onClick={() => navigate(`/tasks?search=${encodeURIComponent(t.task_key || t.title)}`)}
                      />
                    </div>
                    <div className="text-xs text-600 font-mono">
                      Geplant an: {t.touched_files_in_room.join(', ')}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {/* Kürzlich nach main übernommen */}
            {selectedRoom.recent_merged_tasks.length > 0 && (
              <div className="flex flex-column gap-1">
                <div className="text-xs font-bold uppercase text-600">
                  Kürzlich nach main übernommen ({selectedRoom.recent_merged_tasks.length})
                </div>
                <div className="flex flex-wrap gap-1">
                  {selectedRoom.recent_merged_tasks.map((t) => (
                    <Tag
                      key={t.id}
                      value={`${t.task_key} · ${t.title.slice(0, 28)}`}
                      severity="success"
                      className="text-xs"
                    />
                  ))}
                </div>
              </div>
            )}

            {/* Dateiliste im Raum */}
            <div className="flex flex-column gap-2 pt-2 border-top-1 surface-border">
              <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                <span className="text-xs font-bold uppercase text-700">
                  Dateien im Raum ({visibleDrawerFiles.length}/{selectedRoom.files.length})
                </span>
                <InputText
                  value={drawerFileSearch}
                  onChange={(e) => setDrawerFileSearch(e.target.value)}
                  placeholder="Datei im Raum filtern..."
                  className="p-inputtext-sm"
                  style={{ width: '210px' }}
                />
              </div>

              <div className="flex flex-column gap-1" style={{ maxHeight: '360px', overflowY: 'auto' }}>
                {visibleDrawerFiles.map((file) => (
                  <div
                    key={file.path}
                    className={`p-2 border-round border-1 text-xs flex flex-column gap-1 ${
                      file.is_hotspot
                        ? 'bg-red-50 border-red-200'
                        : file.active_task_keys.length > 0
                          ? 'bg-orange-50 border-orange-200'
                          : 'surface-0 surface-border'
                    }`}
                  >
                    <div className="flex align-items-center justify-content-between gap-2">
                      <code className="font-mono text-800" style={{ wordBreak: 'break-all' }}>
                        {file.path}
                      </code>
                      <span className="text-500 white-space-nowrap">{formatBytes(file.size)}</span>
                    </div>
                    {(file.active_task_keys.length > 0 || file.planned_task_keys.length > 0) && (
                      <div className="flex flex-wrap gap-1">
                        {file.is_hotspot && <Tag value="Hotspot" severity="danger" className="text-xs" />}
                        {file.active_task_keys.map((k) => (
                          <Tag key={`a-${k}`} value={`Aktiv: ${k}`} severity="warning" className="text-xs font-mono" />
                        ))}
                        {file.planned_task_keys.map((k) => (
                          <Tag key={`p-${k}`} value={`Geplant: ${k}`} severity="info" className="text-xs font-mono" />
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </Sidebar>
    </div>
  );
};
