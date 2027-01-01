import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Tag } from 'primereact/tag';
import { ApiError, api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type {
  Application,
  DesignMockup,
  DesignMockupPin,
  DesignMockupPinKind,
  DesignMockupTargetKind,
  Task,
} from '../types';
import { withBase } from '../utils/basePath';

interface DesignMockupsGalleryProps {
  taskId?: string | null;
  applicationId?: string | null;
  compact?: boolean;
  onChanged?: () => void;
}

interface TargetPreset {
  label: string;
  target_kind: DesignMockupTargetKind;
  width: number;
  height: number;
  grayscale: boolean;
}

const TARGET_PRESETS: TargetPreset[] = [
  { label: 'E-Paper 7,5" (800×480, Graustufen)', target_kind: 'epaper', width: 800, height: 480, grayscale: true },
  { label: 'E-Paper 4,2" (400×300, Graustufen)', target_kind: 'epaper', width: 400, height: 300, grayscale: true },
  { label: 'E-Paper 2,9" (296×128, Graustufen)', target_kind: 'epaper', width: 296, height: 128, grayscale: true },
  { label: 'ESP32-Display (320×240)', target_kind: 'display', width: 320, height: 240, grayscale: false },
  { label: 'ESP32-Display (480×320)', target_kind: 'display', width: 480, height: 320, grayscale: false },
  { label: 'Native App Mobile (390×844)', target_kind: 'native_app', width: 390, height: 844, grayscale: false },
  { label: 'PDF A4 Hochformat (794×1123)', target_kind: 'pdf', width: 794, height: 1123, grayscale: false },
  { label: 'E-Mail-Vorlage (600×800)', target_kind: 'email', width: 600, height: 800, grayscale: false },
];

const TARGET_KIND_OPTIONS: Array<{ label: string; value: DesignMockupTargetKind }> = [
  { label: 'E-Paper (Graustufen)', value: 'epaper' },
  { label: 'Geräte-Display (ESP32 / TFT)', value: 'display' },
  { label: 'Native App (ohne Web)', value: 'native_app' },
  { label: 'PDF-Dokument', value: 'pdf' },
  { label: 'E-Mail-Vorlage', value: 'email' },
];

function targetKindLabel(kind: string): string {
  return TARGET_KIND_OPTIONS.find((o) => o.value === kind)?.label || kind;
}

function renderStatusMeta(status: string): { label: string; severity: 'success' | 'info' | 'warning' | 'danger' } {
  if (status === 'ready') return { label: 'Gerendert', severity: 'success' };
  if (status === 'generating') return { label: 'Wird erzeugt…', severity: 'info' };
  if (status === 'failed') return { label: 'Fehler', severity: 'danger' };
  return { label: 'Entwurf', severity: 'warning' };
}

export const DesignMockupsGallery: React.FC<DesignMockupsGalleryProps> = ({
  taskId = null,
  applicationId = null,
  compact = false,
  onChanged,
}) => {
  const notify = useNotify();
  const uploadRef = useRef<HTMLInputElement>(null);

  const [mockups, setMockups] = useState<DesignMockup[]>([]);
  const [applications, setApplications] = useState<Application[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loading, setLoading] = useState(false);

  const [filterAppId, setFilterAppId] = useState<string>(applicationId || '');
  const [filterKind, setFilterKind] = useState<string>('');
  const [searchQuery, setSearchQuery] = useState('');

  const [createDialogMode, setCreateDialogMode] = useState<'create' | 'generate' | null>(null);
  const [formTaskId, setFormTaskId] = useState<string>(taskId || '');
  const [formAppId, setFormAppId] = useState<string>(applicationId || '');
  const [formTitle, setFormTitle] = useState('');
  const [formKind, setFormKind] = useState<DesignMockupTargetKind>('epaper');
  const [formWidth, setFormWidth] = useState<number>(800);
  const [formHeight, setFormHeight] = useState<number>(480);
  const [formGrayscale, setFormGrayscale] = useState<boolean>(true);
  const [formHtml, setFormHtml] = useState('');
  const [formInstructions, setFormInstructions] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const [selected, setSelected] = useState<DesignMockup | null>(null);
  const [detailBusy, setDetailBusy] = useState(false);
  const [showHtmlEditor, setShowHtmlEditor] = useState(false);
  const [htmlDraft, setHtmlDraft] = useState('');
  const [actualSize, setActualSize] = useState(false);
  const [imageBust, setImageBust] = useState<number>(0);

  const [pendingPin, setPendingPin] = useState<{ x_pct: number; y_pct: number } | null>(null);
  const [pinMessage, setPinMessage] = useState('');
  const [pinKind, setPinKind] = useState<DesignMockupPinKind>('note');
  const [pinBusy, setPinBusy] = useState(false);
  const [activePinId, setActivePinId] = useState<string | null>(null);

  const loadMockups = useCallback(async () => {
    setLoading(true);
    try {
      const list = await api.getDesignMockups({
        task_id: taskId || undefined,
        application_id: (!taskId && (applicationId || filterAppId)) || undefined,
        target_kind: filterKind || undefined,
      });
      setMockups(list);
    } catch {
      setMockups([]);
    } finally {
      setLoading(false);
    }
  }, [taskId, applicationId, filterAppId, filterKind]);

  useEffect(() => {
    void loadMockups();
  }, [loadMockups]);

  useEffect(() => {
    if (taskId) return;
    api.getApplications().then(setApplications).catch(() => setApplications([]));
    api.getTasks().then(setTasks).catch(() => setTasks([]));
  }, [taskId]);

  const hasGenerating = useMemo(
    () => mockups.some((m) => m.render_status === 'generating') || selected?.render_status === 'generating',
    [mockups, selected],
  );

  useEffect(() => {
    if (!hasGenerating) return;
    const timer = window.setInterval(() => {
      void loadMockups();
      if (selected) {
        api
          .getDesignMockup(selected.id)
          .then((fresh) => {
            setSelected(fresh);
            setHtmlDraft(fresh.html_source || '');
            setImageBust(Date.now());
          })
          .catch(() => undefined);
      }
    }, 4000);
    return () => window.clearInterval(timer);
  }, [hasGenerating, loadMockups, selected]);

  const openCreateDialog = (mode: 'create' | 'generate') => {
    setCreateDialogMode(mode);
    setFormTaskId(taskId || '');
    setFormAppId(applicationId || filterAppId || '');
    setFormTitle('');
    setFormKind('epaper');
    setFormWidth(800);
    setFormHeight(480);
    setFormGrayscale(true);
    setFormHtml('');
    setFormInstructions('');
  };

  const applyPreset = (preset: TargetPreset) => {
    setFormKind(preset.target_kind);
    setFormWidth(preset.width);
    setFormHeight(preset.height);
    setFormGrayscale(preset.grayscale);
  };

  const openDetail = async (mockup: DesignMockup) => {
    setSelected(mockup);
    setPendingPin(null);
    setPinMessage('');
    setActivePinId(null);
    setShowHtmlEditor(false);
    setHtmlDraft(mockup.html_source || '');
    try {
      const fresh = await api.getDesignMockup(mockup.id);
      setSelected(fresh);
      setHtmlDraft(fresh.html_source || '');
    } catch {
      // keep summary view
    }
  };

  const handleSubmitCreateOrGenerate = async () => {
    if (createDialogMode === 'create' && !formTitle.trim()) {
      notify.warn('Bitte einen Titel für das Entwurfsbild eingeben.');
      return;
    }
    setSubmitting(true);
    try {
      if (createDialogMode === 'generate') {
        const created = await api.generateDesignMockup({
          task_id: formTaskId || null,
          application_id: formAppId || null,
          title: formTitle.trim() || 'Entwurfsbild',
          target_kind: formKind,
          width: formWidth,
          height: formHeight,
          grayscale: formKind === 'epaper' ? true : formGrayscale,
          instructions: formInstructions,
        });
        notify.success('KI-Erzeugung im Worker gestartet.');
        setCreateDialogMode(null);
        await loadMockups();
        await openDetail(created);
      } else {
        const created = await api.createDesignMockup({
          task_id: formTaskId || null,
          application_id: formAppId || null,
          title: formTitle.trim(),
          target_kind: formKind,
          width: formWidth,
          height: formHeight,
          grayscale: formKind === 'epaper' ? true : formGrayscale,
          html_source: formHtml,
          render_now: Boolean(formHtml.trim()),
        });
        notify.success(created.has_image ? 'Entwurfsbild erstellt und gerendert.' : 'Entwurfsbild angelegt.');
        setCreateDialogMode(null);
        await loadMockups();
        await openDetail(created);
      }
      onChanged?.();
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Entwurfsbild konnte nicht gespeichert werden.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleRenderSelected = async () => {
    if (!selected) return;
    setDetailBusy(true);
    try {
      const updated = await api.renderDesignMockup(selected.id, {
        html_source: htmlDraft,
      });
      setSelected(updated);
      setHtmlDraft(updated.html_source || '');
      setImageBust(Date.now());
      await loadMockups();
      onChanged?.();
      notify.success('Entwurfsbild im Headless-Browser (TW-202) gerendert.');
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Rendering fehlgeschlagen.');
    } finally {
      setDetailBusy(false);
    }
  };

  const handleRegenerateAi = async () => {
    if (!selected) return;
    setDetailBusy(true);
    try {
      const updated = await api.generateDesignMockup({
        mockup_id: selected.id,
        task_id: selected.task_id ?? null,
        application_id: selected.application_id ?? null,
        title: selected.title,
        target_kind: selected.target_kind,
        width: selected.width,
        height: selected.height,
        grayscale: selected.grayscale,
      });
      setSelected(updated);
      await loadMockups();
      notify.info('Neue KI-Erzeugung (inkl. offener Pins) im Worker gestartet.');
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'KI-Erzeugung konnte nicht gestartet werden.');
    } finally {
      setDetailBusy(false);
    }
  };

  const handleUploadPng = async (file: File) => {
    if (!selected) return;
    setDetailBusy(true);
    try {
      const updated = await api.uploadDesignMockupImage(selected.id, file);
      // Inzwischen kann ein anderer Entwurf offen sein oder keiner
      setSelected((current) => (current?.id === updated.id ? updated : current));
      setImageBust(Date.now());
      await loadMockups();
      onChanged?.();
      notify.success('PNG-Entwurf übernommen.');
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Upload fehlgeschlagen.');
    } finally {
      setDetailBusy(false);
    }
  };

  const handleCanvasClick = (event: React.MouseEvent<HTMLDivElement>) => {
    if (!selected?.has_image) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const clamp = (val: number) => Math.max(0, Math.min(100, Math.round(val * 100) / 100));
    const x_pct = clamp(((event.clientX - rect.left) / rect.width) * 100);
    const y_pct = clamp(((event.clientY - rect.top) / rect.height) * 100);
    setPendingPin({ x_pct, y_pct });
    setPinMessage('');
    setPinKind('note');
  };

  const handleSavePin = async () => {
    if (!selected || !pendingPin || !pinMessage.trim()) return;
    setPinBusy(true);
    try {
      const createdPin = await api.createDesignMockupPin(selected.id, {
        x_pct: pendingPin.x_pct,
        y_pct: pendingPin.y_pct,
        message: pinMessage.trim(),
        kind: pinKind,
      });
      const nextPins = [...selected.pins, createdPin];
      const nextSelected = {
        ...selected,
        pins: nextPins,
        open_pins_count: nextPins.filter((p) => p.status === 'open').length,
      };
      setSelected(nextSelected);
      setPendingPin(null);
      setPinMessage('');
      setActivePinId(createdPin.id);
      await loadMockups();
      onChanged?.();
      notify.success(`Feedback-Pin #${createdPin.pin_number} gespeichert.`);
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Feedback-Pin konnte nicht gespeichert werden.');
    } finally {
      setPinBusy(false);
    }
  };

  const handleTogglePinStatus = async (pin: DesignMockupPin) => {
    if (!selected) return;
    const nextStatus = pin.status === 'open' ? 'resolved' : 'open';
    try {
      const updatedPin = await api.updateDesignMockupPin(selected.id, pin.id, { status: nextStatus });
      const nextPins = selected.pins.map((p) => (p.id === pin.id ? updatedPin : p));
      setSelected({
        ...selected,
        pins: nextPins,
        open_pins_count: nextPins.filter((p) => p.status === 'open').length,
      });
      await loadMockups();
      onChanged?.();
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Pin-Status konnte nicht aktualisiert werden.');
    }
  };

  const handleDeletePin = async (pinId: string) => {
    if (!selected) return;
    try {
      await api.deleteDesignMockupPin(selected.id, pinId);
      const nextPins = selected.pins.filter((p) => p.id !== pinId);
      setSelected({
        ...selected,
        pins: nextPins,
        open_pins_count: nextPins.filter((p) => p.status === 'open').length,
      });
      await loadMockups();
      onChanged?.();
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Pin konnte nicht gelöscht werden.');
    }
  };

  const handleDeleteMockup = async (mockupId: string) => {
    try {
      await api.deleteDesignMockup(mockupId);
      if (selected?.id === mockupId) setSelected(null);
      await loadMockups();
      onChanged?.();
      notify.success('Entwurfsbild entfernt.');
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Entwurfsbild konnte nicht gelöscht werden.');
    }
  };

  const filtered = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return mockups;
    return mockups.filter(
      (m) =>
        m.title.toLowerCase().includes(q) ||
        m.task_key.toLowerCase().includes(q) ||
        m.application_name.toLowerCase().includes(q),
    );
  }, [mockups, searchQuery]);

  return (
    <div className="flex flex-column gap-3" data-testid="design-mockups-gallery">
      <div className="surface-card border-1 surface-border border-round p-3 flex flex-wrap align-items-center justify-content-between gap-2">
        <div className="flex flex-column gap-1">
          <span className="font-bold text-sm text-900">
            <i className="pi pi-images mr-2 text-primary" />
            Entwurfsbilder-Galerie (Design Guide → Headless-PNG)
          </span>
          <span className="text-xs text-600">
            Vorlagen ohne Story-Schalter für E-Paper (Graustufen), ESP32-Displays, native Apps, PDF und E-Mails.
          </span>
        </div>
        <div className="flex flex-wrap align-items-center gap-2">
          <Button
            type="button"
            size="small"
            icon="pi pi-sparkles"
            label="Per KI erzeugen"
            onClick={() => openCreateDialog('generate')}
          />
          <Button
            type="button"
            size="small"
            outlined
            icon="pi pi-plus"
            label="Entwurfsbild anlegen"
            onClick={() => openCreateDialog('create')}
          />
        </div>
      </div>

      {!compact && (
        <div className="flex flex-wrap align-items-center gap-2">
          <InputText
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Entwurfsbild, Story (TW-...) oder Anwendung suchen..."
            className="p-inputtext-sm flex-1"
            style={{ minWidth: '220px' }}
          />
          {!taskId && !applicationId && (
            <Dropdown
              value={filterAppId}
              options={[
                { label: 'Alle Anwendungen', value: '' },
                ...applications.map((a) => ({ label: a.name, value: a.id })),
              ]}
              onChange={(e) => setFilterAppId(e.value ?? '')}
              className="p-inputtext-sm"
              style={{ minWidth: '200px' }}
            />
          )}
          <Dropdown
            value={filterKind}
            options={[{ label: 'Alle Zieltypen', value: '' }, ...TARGET_KIND_OPTIONS]}
            onChange={(e) => setFilterKind(e.value ?? '')}
            className="p-inputtext-sm"
            style={{ minWidth: '200px' }}
          />
        </div>
      )}

      {loading && mockups.length === 0 ? (
        <div className="text-xs text-500 p-3">Entwurfsbilder werden geladen…</div>
      ) : filtered.length === 0 ? (
        <div className="surface-50 border-1 surface-border border-round p-4 text-center text-xs text-600">
          Noch keine Entwurfsbilder vorhanden. Erzeuge ein Entwurfsbild aus den Tokens des Design Guides.
        </div>
      ) : (
        <div className="grid">
          {filtered.map((m) => {
            const st = renderStatusMeta(m.render_status);
            return (
              <div key={m.id} className={compact ? 'col-12 md:col-6' : 'col-12 md:col-6 lg:col-4'}>
                <div
                  className="surface-card border-1 surface-border border-round p-3 h-full flex flex-column gap-2 cursor-pointer hover:border-primary transition-colors"
                  onClick={() => void openDetail(m)}
                >
                  <div className="flex align-items-start justify-content-between gap-2">
                    <span className="font-semibold text-sm text-900">{m.title}</span>
                    <Tag value={st.label} severity={st.severity} />
                  </div>
                  <div
                    className="surface-100 border-1 surface-border border-round flex align-items-center justify-content-center overflow-hidden"
                    style={{ height: '160px' }}
                  >
                    {m.has_image && m.image_url ? (
                      <img
                        src={withBase(m.image_url)}
                        alt={m.title}
                        style={{ maxWidth: '100%', maxHeight: '100%', objectFit: 'contain' }}
                      />
                    ) : m.render_status === 'generating' ? (
                      <div className="text-xs text-600 flex align-items-center gap-2">
                        <i className="pi pi-spin pi-spinner text-primary" />
                        <span>Wird im Worker gerendert…</span>
                      </div>
                    ) : (
                      <span className="text-xs text-500">Noch kein PNG gerendert</span>
                    )}
                  </div>
                  <div className="flex flex-wrap align-items-center gap-1 text-xs">
                    <Tag value={targetKindLabel(m.target_kind)} severity="secondary" />
                    <Tag value={`${m.width}×${m.height} px`} severity="info" />
                    {m.grayscale && <Tag value="Graustufen" severity="contrast" />}
                    {m.task_key && <Tag value={m.task_key} severity="warning" />}
                    {m.open_pins_count > 0 && <Tag value={`${m.open_pins_count} offen`} severity="danger" />}
                  </div>
                  <div className="text-xs text-600 flex justify-content-between">
                    <span>{m.design_guide_name || 'Ohne Design Guide'}{m.tokens_version ? ` (v${m.tokens_version})` : ''}</span>
                    <span>{m.pins.length} Pin(s)</span>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Dialog: Neu anlegen / Per KI erzeugen */}
      <Dialog
        visible={createDialogMode !== null}
        onHide={() => setCreateDialogMode(null)}
        header={createDialogMode === 'generate' ? 'Entwurfsbild per KI aus Design Guide erzeugen' : 'Entwurfsbild anlegen'}
        style={{ width: 'min(42rem, 96vw)' }}
        modal
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" text label="Abbrechen" onClick={() => setCreateDialogMode(null)} />
            <Button
              type="button"
              icon={createDialogMode === 'generate' ? 'pi pi-sparkles' : 'pi pi-check'}
              label={createDialogMode === 'generate' ? 'Erzeugung im Worker starten' : 'Speichern'}
              loading={submitting}
              onClick={() => void handleSubmitCreateOrGenerate()}
            />
          </div>
        }
      >
        <div className="p-fluid flex flex-column gap-3 text-sm">
          <div className="field m-0">
            <label htmlFor="mockup-title" className="font-semibold text-xs">Titel des Entwurfsbilds</label>
            <InputText
              id="mockup-title"
              aria-label="Titel des Entwurfsbilds"
              value={formTitle}
              onChange={(e) => setFormTitle(e.target.value)}
              placeholder="z. B. Stall-E-Paper Hauptansicht"
            />
          </div>
          {!taskId && (
            <div className="grid">
              {!applicationId && (
                <div className="col-12 md:col-6 field m-0">
                  <label className="font-semibold text-xs">Anwendung</label>
                  <Dropdown
                    value={formAppId}
                    options={[
                      { label: 'Aus Story ableiten', value: '' },
                      ...applications.map((a) => ({ label: a.name, value: a.id })),
                    ]}
                    onChange={(e) => setFormAppId(e.value ?? '')}
                  />
                </div>
              )}
              <div className="col-12 md:col-6 field m-0">
                <label className="font-semibold text-xs">Story (optional)</label>
                <Dropdown
                  value={formTaskId}
                  options={[
                    { label: 'Keine Story verknüpft', value: '' },
                    ...tasks.map((t) => ({
                      label: t.task_key ? `${t.task_key} · ${t.title}` : t.title,
                      value: t.id,
                    })),
                  ]}
                  onChange={(e) => setFormTaskId(e.value ?? '')}
                  filter
                />
              </div>
            </div>
          )}
          <div className="field m-0">
            <label className="font-semibold text-xs">Vorlage / Zielgröße</label>
            <Dropdown
              value={null}
              options={TARGET_PRESETS.map((p) => ({ label: p.label, value: p }))}
              onChange={(e) => e.value && applyPreset(e.value as TargetPreset)}
              placeholder="Voreinstellung wählen (z. B. E-Paper 800×480)..."
            />
          </div>
          <div className="grid">
            <div className="col-12 md:col-4 field m-0">
              <label className="font-semibold text-xs">Zieltyp</label>
              <Dropdown
                value={formKind}
                options={TARGET_KIND_OPTIONS}
                onChange={(e) => {
                  const next = e.value as DesignMockupTargetKind;
                  setFormKind(next);
                  if (next === 'epaper') setFormGrayscale(true);
                }}
              />
            </div>
            <div className="col-6 md:col-4 field m-0">
              <label className="font-semibold text-xs">Breite (px)</label>
              <InputNumber value={formWidth} onValueChange={(e) => setFormWidth(e.value || 800)} min={64} max={4096} />
            </div>
            <div className="col-6 md:col-4 field m-0">
              <label className="font-semibold text-xs">Höhe (px)</label>
              <InputNumber value={formHeight} onValueChange={(e) => setFormHeight(e.value || 480)} min={64} max={4096} />
            </div>
          </div>
          <div className="flex align-items-center gap-2">
            <Checkbox
              inputId="mockup-grayscale"
              checked={formKind === 'epaper' ? true : formGrayscale}
              disabled={formKind === 'epaper'}
              onChange={(e) => setFormGrayscale(Boolean(e.checked))}
            />
            <label htmlFor="mockup-grayscale" className="text-xs cursor-pointer">
              Graustufen (für E-Paper verpflichtend)
            </label>
          </div>
          {createDialogMode === 'generate' ? (
            <div className="field m-0">
              <label className="font-semibold text-xs">Zusätzliche Anweisungen / Testdaten</label>
              <InputTextarea
                value={formInstructions}
                onChange={(e) => setFormInstructions(e.target.value)}
                rows={4}
                placeholder="z. B. Zeige Stalltemperatur 21,4 °C, Lüftung 65 %, letzte Fütterung 06:30 Uhr..."
              />
            </div>
          ) : (
            <div className="field m-0">
              <label className="font-semibold text-xs">HTML-Quelltext (optional – nutzt var(--...) aus dem Design Guide)</label>
              <InputTextarea
                value={formHtml}
                onChange={(e) => setFormHtml(e.target.value)}
                rows={5}
                className="font-mono text-xs"
                placeholder='<main style="background:var(--color-bg,#fff);color:var(--color-fg,#111)">...</main>'
              />
            </div>
          )}
        </div>
      </Dialog>

      {/* Detail-Dialog: Bild mit interaktiven Feedback-Pins, HTML & Design-Tokens */}
      <Dialog
        visible={selected !== null}
        onHide={() => setSelected(null)}
        header={selected ? `${selected.title} (${selected.width}×${selected.height} px${selected.grayscale ? ', Graustufen' : ''})` : ''}
        style={{ width: 'min(76rem, 96vw)' }}
        modal
      >
        {selected && (
          <div className="flex flex-column gap-3">
            <div className="flex flex-wrap align-items-center justify-content-between gap-2">
              <div className="flex flex-wrap align-items-center gap-2 text-xs">
                <Tag value={targetKindLabel(selected.target_kind)} severity="secondary" />
                <Tag value={`${selected.width}×${selected.height} px`} severity="info" />
                {selected.grayscale && <Tag value="Graustufen" severity="contrast" />}
                {selected.task_key && <Tag value={selected.task_key} severity="warning" />}
                {selected.design_guide_name && (
                  <span className="text-600">
                    Guide: <strong>{selected.design_guide_name}</strong>
                    {selected.tokens_version ? ` (v${selected.tokens_version})` : ''}
                  </span>
                )}
              </div>
              <div className="flex flex-wrap align-items-center gap-2">
                <input
                  ref={uploadRef}
                  type="file"
                  accept="image/png"
                  style={{ display: 'none' }}
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file) void handleUploadPng(file);
                    e.target.value = '';
                  }}
                />
                <Button
                  type="button"
                  size="small"
                  outlined
                  icon="pi pi-code"
                  label={showHtmlEditor ? 'HTML ausblenden' : 'HTML & Tokens'}
                  onClick={() => setShowHtmlEditor((v) => !v)}
                />
                <Button
                  type="button"
                  size="small"
                  outlined
                  icon="pi pi-refresh"
                  label="Im Headless-Browser rendern"
                  disabled={!htmlDraft.trim() || detailBusy}
                  loading={detailBusy}
                  onClick={() => void handleRenderSelected()}
                />
                <Button
                  type="button"
                  size="small"
                  icon="pi pi-sparkles"
                  label="Per KI neu erzeugen"
                  disabled={detailBusy || selected.render_status === 'generating'}
                  onClick={() => void handleRegenerateAi()}
                />
                <Button
                  type="button"
                  size="small"
                  outlined
                  severity="secondary"
                  icon="pi pi-upload"
                  label="PNG hochladen"
                  disabled={detailBusy}
                  onClick={() => uploadRef.current?.click()}
                />
                <Button
                  type="button"
                  size="small"
                  text
                  severity="danger"
                  icon="pi pi-trash"
                  aria-label="Entwurfsbild löschen"
                  onClick={() => void handleDeleteMockup(selected.id)}
                />
              </div>
            </div>

            {selected.render_error && (
              <div className="p-2 border-round bg-red-50 border-1 border-red-200 text-xs text-red-800">
                {selected.render_error}
              </div>
            )}

            {showHtmlEditor && (
              <div className="grid">
                <div className="col-12 md:col-8 flex flex-column gap-1">
                  <label className="text-xs font-semibold text-700">HTML-Quelltext (Entwurf)</label>
                  <InputTextarea
                    value={htmlDraft}
                    onChange={(e) => setHtmlDraft(e.target.value)}
                    rows={8}
                    className="w-full font-mono text-xs"
                  />
                </div>
                <div className="col-12 md:col-4 flex flex-column gap-1">
                  <label className="text-xs font-semibold text-700">CSS-Variablen aus Design Guide</label>
                  <InputTextarea
                    value={selected.tokens_css || '/* Keine Design-Tokens hinterlegt */'}
                    readOnly
                    rows={8}
                    className="w-full font-mono text-xs surface-100"
                  />
                </div>
              </div>
            )}

            <div className="grid">
              <div className="col-12 lg:col-8 flex flex-column gap-2">
                <div className="flex align-items-center justify-content-between text-xs text-600">
                  <span>Klicke direkt auf das Bild, um einen Feedback-Pin zu setzen.</span>
                  <Button
                    type="button"
                    size="small"
                    text
                    icon={actualSize ? 'pi pi-compress' : 'pi pi-expand'}
                    label={actualSize ? 'In Fenster einpassen' : `Originalgröße (${selected.width}×${selected.height})`}
                    onClick={() => setActualSize((v) => !v)}
                  />
                </div>

                {selected.has_image && selected.image_url ? (
                  <div className="surface-100 border-1 surface-border border-round p-2 overflow-auto text-center">
                    <div
                      data-testid="mockup-pin-canvas"
                      onClick={handleCanvasClick}
                      className="relative inline-block cursor-crosshair select-none"
                      style={{ maxWidth: actualSize ? 'none' : '100%' }}
                    >
                      <img
                        src={withBase(`${selected.image_url}${imageBust ? `?t=${imageBust}` : ''}`)}
                        alt={selected.title}
                        className="block border-1 surface-border"
                        style={
                          actualSize
                            ? { width: `${selected.width}px`, height: `${selected.height}px` }
                            : { maxWidth: '100%', height: 'auto', display: 'block' }
                        }
                      />
                      {selected.pins.map((pin) => {
                        const isSelected = activePinId === pin.id;
                        const bg =
                          pin.status === 'resolved'
                            ? '#16a34a'
                            : pin.kind === 'approval'
                              ? '#0284c7'
                              : '#ea580c';
                        return (
                          <button
                            key={pin.id}
                            type="button"
                            data-testid={`mockup-pin-marker-${pin.pin_number}`}
                            title={`#${pin.pin_number}: ${pin.message}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              setActivePinId(pin.id);
                            }}
                            style={{
                              position: 'absolute',
                              left: `${pin.x_pct}%`,
                              top: `${pin.y_pct}%`,
                              transform: 'translate(-50%, -50%)',
                              width: '24px',
                              height: '24px',
                              borderRadius: '9999px',
                              backgroundColor: bg,
                              color: '#ffffff',
                              border: isSelected ? '2px solid #111827' : '2px solid #ffffff',
                              fontSize: '11px',
                              fontWeight: 700,
                              cursor: 'pointer',
                              boxShadow: '0 2px 6px rgba(0,0,0,0.35)',
                            }}
                          >
                            {pin.pin_number}
                          </button>
                        );
                      })}
                      {pendingPin && (
                        <span
                          style={{
                            position: 'absolute',
                            left: `${pendingPin.x_pct}%`,
                            top: `${pendingPin.y_pct}%`,
                            transform: 'translate(-50%, -50%)',
                            width: '22px',
                            height: '22px',
                            borderRadius: '9999px',
                            backgroundColor: '#7c3aed',
                            border: '2px solid #ffffff',
                            pointerEvents: 'none',
                          }}
                        />
                      )}
                    </div>
                  </div>
                ) : (
                  <div className="surface-50 border-1 surface-border border-round p-5 text-center text-xs text-600">
                    {selected.render_status === 'generating'
                      ? 'Das Entwurfsbild wird gerade im Worker aus dem Design Guide erzeugt und gerendert…'
                      : 'Noch kein Bild vorhanden. HTML bearbeiten und rendern, PNG hochladen oder per KI erzeugen.'}
                  </div>
                )}

                {pendingPin && (
                  <div className="surface-50 border-1 border-purple-300 border-round p-3 flex flex-column gap-2 text-xs">
                    <div className="flex justify-content-between align-items-center">
                      <span className="font-semibold text-900">
                        Neuer Feedback-Pin bei {pendingPin.x_pct.toFixed(1)}%, {pendingPin.y_pct.toFixed(1)}%
                      </span>
                      <Button type="button" size="small" text label="Abbrechen" onClick={() => setPendingPin(null)} />
                    </div>
                    <InputTextarea
                      value={pinMessage}
                      onChange={(e) => setPinMessage(e.target.value)}
                      rows={2}
                      placeholder="Rückmeldung zu dieser Stelle..."
                    />
                    <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                      <div className="tw-toggle-bar gap-2">
                        <Button
                          type="button"
                          size="small"
                          outlined={pinKind !== 'note'}
                          label="Rückmeldung"
                          onClick={() => setPinKind('note')}
                        />
                        <Button
                          type="button"
                          size="small"
                          outlined={pinKind !== 'approval'}
                          severity="success"
                          label="Passt so"
                          onClick={() => {
                            setPinKind('approval');
                            if (!pinMessage.trim()) setPinMessage('Passt so');
                          }}
                        />
                      </div>
                      <Button
                        type="button"
                        size="small"
                        icon="pi pi-map-marker"
                        label="Pin speichern"
                        loading={pinBusy}
                        disabled={!pinMessage.trim() || pinBusy}
                        onClick={() => void handleSavePin()}
                      />
                    </div>
                  </div>
                )}
              </div>

              <div className="col-12 lg:col-4 flex flex-column gap-2">
                <div className="font-bold text-xs uppercase text-600">
                  Feedback-Pins ({selected.pins.length})
                </div>
                {selected.pins.length === 0 ? (
                  <span className="text-xs text-500">Noch keine Feedback-Pins gesetzt.</span>
                ) : (
                  <div className="flex flex-column gap-2">
                    {selected.pins.map((pin) => (
                      <div
                        key={pin.id}
                        className={`border-1 border-round p-2 text-xs flex flex-column gap-1 ${
                          activePinId === pin.id ? 'border-primary bg-blue-50' : 'surface-border surface-50'
                        }`}
                        onClick={() => setActivePinId(pin.id)}
                      >
                        <div className="flex align-items-center justify-content-between gap-2">
                          <span className="font-bold text-900">
                            Pin #{pin.pin_number} ({pin.x_pct.toFixed(0)}%, {pin.y_pct.toFixed(0)}%)
                          </span>
                          <div className="flex gap-1">
                            {pin.kind === 'approval' && <Tag value="Passt so" severity="info" />}
                            <Tag
                              value={pin.status === 'resolved' ? 'Erledigt' : 'Offen'}
                              severity={pin.status === 'resolved' ? 'success' : 'warning'}
                            />
                          </div>
                        </div>
                        <div className="text-800 whitespace-pre-wrap">{pin.message}</div>
                        <div className="flex align-items-center justify-content-between text-500 mt-1">
                          <span>{pin.author_name}</span>
                          <div className="flex gap-1">
                            <Button
                              type="button"
                              size="small"
                              text
                              label={pin.status === 'open' ? 'Erledigt' : 'Wieder öffnen'}
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleTogglePinStatus(pin);
                              }}
                            />
                            <Button
                              type="button"
                              size="small"
                              text
                              severity="danger"
                              icon="pi pi-trash"
                              aria-label={`Pin #${pin.pin_number} löschen`}
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleDeletePin(pin.id);
                              }}
                            />
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </Dialog>
    </div>
  );
};
