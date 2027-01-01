import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Column } from 'primereact/column';
import { confirmDialog, ConfirmDialog } from 'primereact/confirmdialog';
import { DataTable } from 'primereact/datatable';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { Password } from 'primereact/password';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { canManageSettings } from '../utils/permissions';
import type {
  NotificationChannel,
  NotificationChannelInput,
  NotificationChannelType,
  NotificationDeliveryRow,
  NotificationGroup,
  NotificationQuietMode,
  NotificationTestState,
} from '../types';

/** Gruppen mit Ab-Werk-Werten (Entscheidung und Fehler an, Kontingent und Info aus). */
export const NOTIFICATION_GROUPS: Array<{ value: NotificationGroup; label: string; hint: string; standard: boolean }> = [
  { value: 'entscheidung', label: 'Entscheidung', hint: 'PR mergen, Rückfrage, Konflikt', standard: true },
  { value: 'fehler', label: 'Fehler', hint: 'CI rot, Lauf fehlgeschlagen', standard: true },
  { value: 'kontingent', label: 'Kontingent', hint: 'KI-Kontingent erschöpft', standard: false },
  { value: 'info', label: 'Info', hint: 'Halt beendet, Lauf fertig', standard: false },
];
const DEFAULT_GROUPS = NOTIFICATION_GROUPS.filter((g) => g.standard).map((g) => g.value);

const QUIET_MODE_OPTIONS: Array<{ label: string; value: NotificationQuietMode }> = [
  { label: 'Verwerfen', value: 'verwerfen' },
  { label: 'Morgens gesammelt senden', value: 'morgens_sammeln' },
];

type FieldKind = 'text' | 'number' | 'bool' | 'list' | 'textarea' | 'select';
interface FieldDef {
  key: string;
  label: string;
  kind: FieldKind;
  placeholder?: string;
  hint?: string;
  /** Standard für Checkboxen, wenn der Kanal den Wert nicht gespeichert hat */
  standard?: boolean;
  options?: Array<{ label: string; value: string }>;
}

/** Formularfelder je Kanaltyp (Schlüssel wie in den Kanal-Tasks TW-413 bis TW-415). */
const FIELD_DEFS: Record<string, FieldDef[]> = {
  MQTT: [
    { key: 'host', label: 'Broker-Host', kind: 'text', placeholder: 'z. B. mqtt.example.org' },
    { key: 'port', label: 'Port', kind: 'number', placeholder: 'leer = 1883 bzw. 8883 mit TLS' },
    { key: 'tls', label: 'TLS verwenden', kind: 'bool', standard: false },
    { key: 'tls_ca_pruefen', label: 'Zertifikat prüfen', kind: 'bool', standard: true },
    { key: 'ca_zertifikat', label: 'Eigenes CA-Zertifikat (PEM, optional)', kind: 'textarea', placeholder: '-----BEGIN CERTIFICATE-----' },
    { key: 'benutzer', label: 'Benutzer (optional)', kind: 'text', placeholder: 'z. B. kikokon' },
    { key: 'client_id', label: 'Client-ID (optional)', kind: 'text', placeholder: 'leer = kikokon-<instanz>' },
    { key: 'topic_praefix', label: 'Topic-Präfix (optional)', kind: 'text', placeholder: 'leer = kikokon/<instanz>' },
    {
      key: 'qos',
      label: 'QoS',
      kind: 'select',
      options: [
        { label: 'Standard (1)', value: '' },
        { label: '0 – höchstens einmal', value: '0' },
        { label: '1 – mindestens einmal', value: '1' },
      ],
    },
  ],
  EMAIL: [
    { key: 'smtp_host', label: 'SMTP-Host', kind: 'text', placeholder: 'z. B. smtp.example.org' },
    {
      key: 'sicherheit',
      label: 'Sicherheit',
      kind: 'select',
      options: [
        { label: 'Standard (STARTTLS)', value: '' },
        { label: 'STARTTLS', value: 'starttls' },
        { label: 'SSL/TLS', value: 'ssl' },
        { label: 'Keine', value: 'keine' },
      ],
    },
    { key: 'port', label: 'Port', kind: 'number', placeholder: 'leer = passend zur Sicherheit' },
    { key: 'benutzer', label: 'Benutzer (optional)', kind: 'text', placeholder: 'z. B. kikokon@example.org' },
    { key: 'absender', label: 'Absender', kind: 'text', placeholder: 'z. B. KIKokon <kikokon@example.org>' },
    { key: 'empfaenger', label: 'Empfänger (Komma oder je Zeile)', kind: 'list', placeholder: 'z. B. po@example.org' },
    { key: 'betreff_praefix', label: 'Betreff-Präfix (optional)', kind: 'text', placeholder: 'leer = [Produktname]' },
    { key: 'entwarnung_senden', label: 'Auch Entwarnung senden (Halt beendet)', kind: 'bool', standard: false },
  ],
  WEBHOOK: [
    {
      key: 'url',
      label: 'URL',
      kind: 'text',
      placeholder: 'z. B. https://ntfy.example.org/kikokon',
      hint: 'Der Host muss unter „Erlaubte Webhook-Hosts“ stehen.',
    },
    { key: 'header_name', label: 'Header-Name für das Token (optional)', kind: 'text', placeholder: 'leer = Authorization' },
  ],
  WEBPUSH: [
    {
      key: 'entwarnung',
      label: 'Wenn ein Halt endet',
      kind: 'select',
      options: [
        { label: 'Meldung still ersetzen (Standard)', value: '' },
        { label: 'Keine Meldung', value: 'keine' },
      ],
      hint: 'Die Geräte melden sich unten unter „Dieses Gerät“ an; Gruppen und Ruhezeit gelten zusätzlich je Gerät.',
    },
  ],
};

type FormValues = Record<string, string | boolean>;

const STATUS_SEVERITY: Record<string, 'success' | 'danger' | 'warning' | 'info'> = {
  SENT: 'success',
  FAILED: 'danger',
  SKIPPED: 'warning',
  PENDING: 'info',
};
const STATUS_LABEL: Record<string, string> = {
  SENT: 'Gesendet',
  FAILED: 'Fehlgeschlagen',
  SKIPPED: 'Übersprungen',
  PENDING: 'Ausstehend',
};

const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));
const formatTime = (iso: string | null) => (iso ? new Date(iso).toLocaleString('de-DE') : '–');

function initialValues(typ: string, channel?: NotificationChannel | null): FormValues {
  const values: FormValues = {};
  for (const field of FIELD_DEFS[typ] ?? []) {
    const raw = channel?.einstellungen?.[field.key];
    if (field.kind === 'bool') {
      values[field.key] = raw === undefined || raw === null || raw === '' ? Boolean(field.standard) : Boolean(raw);
    } else if (field.kind === 'list') {
      values[field.key] = Array.isArray(raw) ? raw.join('\n') : String(raw ?? '');
    } else {
      values[field.key] = raw === undefined || raw === null ? '' : String(raw);
    }
  }
  return values;
}

function buildSettings(typ: string, values: FormValues): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const field of FIELD_DEFS[typ] ?? []) {
    const value = values[field.key];
    if (field.kind === 'bool') {
      out[field.key] = Boolean(value);
      continue;
    }
    const text = String(value ?? '').trim();
    if (!text) continue;
    if (field.kind === 'number' || field.key === 'qos') {
      const num = Number(text);
      out[field.key] = Number.isFinite(num) ? num : text;
    } else if (field.kind === 'list') {
      out[field.key] = text.split(/[\s,;]+/).filter(Boolean);
    } else {
      out[field.key] = text;
    }
  }
  return out;
}

const labelStyle = { display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' } as const;

export interface NotificationChannelFormProps {
  types: NotificationChannelType[];
  channel?: NotificationChannel | null;
  onSaved: (channel: NotificationChannel) => void;
  onCancel: () => void;
}

/** Formular für einen Kanal; Felder passend zum Typ. Das Geheimnis wird nie angezeigt (leer = unverändert). */
export function NotificationChannelForm({ types, channel, onSaved, onCancel }: NotificationChannelFormProps) {
  const notify = useNotify();
  const editing = Boolean(channel);
  const [typ, setTyp] = useState<string>(channel?.typ ?? types[0]?.typ ?? '');
  const [name, setName] = useState(channel?.name ?? '');
  const [aktiv, setAktiv] = useState(channel?.aktiv ?? true);
  const [values, setValues] = useState<FormValues>(() => initialValues(channel?.typ ?? types[0]?.typ ?? '', channel));
  const [geheimnis, setGeheimnis] = useState('');
  const [geheimnisLoeschen, setGeheimnisLoeschen] = useState(false);
  const [gruppen, setGruppen] = useState<NotificationGroup[]>(channel?.gruppen ?? DEFAULT_GROUPS);
  const [von, setVon] = useState(channel?.ruhezeit_von ?? '');
  const [bis, setBis] = useState(channel?.ruhezeit_bis ?? '');
  const [modus, setModus] = useState<NotificationQuietMode>(channel?.ruhezeit_modus ?? 'verwerfen');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const typeInfo = types.find((t) => t.typ === typ);
  const fields = FIELD_DEFS[typ] ?? [];
  const idPrefix = `notif-${channel?.id ?? 'neu'}`;

  const changeType = (next: string) => {
    setTyp(next);
    setValues(initialValues(next, null));
  };

  const toggleGroup = (group: NotificationGroup, checked: boolean) =>
    setGruppen((prev) => (checked ? [...prev.filter((g) => g !== group), group] : prev.filter((g) => g !== group)));

  const submit = async () => {
    setError('');
    if (!name.trim()) {
      setError('Bitte einen Namen eintragen.');
      return;
    }
    if (Boolean(von) !== Boolean(bis)) {
      setError('Ruhezeit braucht Beginn und Ende (oder beide leer lassen).');
      return;
    }
    const data: NotificationChannelInput = {
      name: name.trim(),
      aktiv,
      einstellungen: buildSettings(typ, values),
      gruppen: NOTIFICATION_GROUPS.map((g) => g.value).filter((g) => gruppen.includes(g)),
      ruhezeit_von: von || null,
      ruhezeit_bis: bis || null,
      ruhezeit_modus: modus,
    };
    if (geheimnis.trim()) data.geheimnis = geheimnis;
    else if (geheimnisLoeschen) data.geheimnis_loeschen = true;
    setBusy(true);
    try {
      const saved = channel
        ? await api.updateNotificationChannel(channel.id, data)
        : await api.createNotificationChannel({ ...data, typ });
      notify.success(`Kanal „${saved.name}“ gespeichert.`, 'Benachrichtigungen');
      onSaved(saved);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const renderField = (field: FieldDef) => {
    const id = `${idPrefix}-${field.key}`;
    const value = values[field.key];
    const set = (next: string | boolean) => setValues((prev) => ({ ...prev, [field.key]: next }));
    if (field.kind === 'bool') {
      return (
        <div key={field.key} className="flex align-items-center gap-2">
          <Checkbox inputId={id} checked={Boolean(value)} onChange={(e) => set(Boolean(e.checked))} />
          <label htmlFor={id} style={{ fontSize: '0.85rem' }}>
            {field.label}
          </label>
        </div>
      );
    }
    return (
      <div key={field.key}>
        <label htmlFor={id} style={labelStyle}>
          {field.label}
        </label>
        {field.kind === 'select' ? (
          <Dropdown
            inputId={id}
            value={String(value ?? '')}
            options={field.options}
            optionLabel="label"
            optionValue="value"
            onChange={(e) => set(String(e.value ?? ''))}
            style={{ width: '100%' }}
          />
        ) : field.kind === 'textarea' || field.kind === 'list' ? (
          <InputTextarea
            id={id}
            value={String(value ?? '')}
            onChange={(e) => set(e.target.value)}
            rows={field.kind === 'list' ? 2 : 4}
            placeholder={field.placeholder}
            style={{ width: '100%' }}
          />
        ) : (
          <InputText
            id={id}
            value={String(value ?? '')}
            onChange={(e) => set(e.target.value)}
            inputMode={field.kind === 'number' ? 'numeric' : undefined}
            placeholder={field.placeholder}
            style={{ width: '100%' }}
          />
        )}
        {field.hint && <small className="text-600">{field.hint}</small>}
      </div>
    );
  };

  const secretLabel = typeInfo?.geheimnis_label ?? 'Geheimnis';
  // Leeres Label = Kanaltyp ohne Geheimnis (Web-Push: den Schlüssel erzeugt die App selbst)
  const hasSecret = secretLabel !== '';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.9rem' }}>
      {!editing && (
        <div>
          <label htmlFor={`${idPrefix}-typ`} style={labelStyle}>
            Kanaltyp
          </label>
          <Dropdown
            inputId={`${idPrefix}-typ`}
            value={typ}
            options={types.map((t) => ({ label: t.label, value: t.typ }))}
            optionLabel="label"
            optionValue="value"
            onChange={(e) => changeType(String(e.value))}
            style={{ width: '100%' }}
          />
        </div>
      )}
      <div>
        <label htmlFor={`${idPrefix}-name`} style={labelStyle}>
          Name
        </label>
        <InputText
          id={`${idPrefix}-name`}
          value={name}
          onChange={(e) => setName(e.target.value)}
          maxLength={120}
          placeholder="z. B. Handy über ntfy"
          style={{ width: '100%' }}
        />
      </div>
      <div className="flex align-items-center gap-2">
        <Checkbox inputId={`${idPrefix}-aktiv`} checked={aktiv} onChange={(e) => setAktiv(Boolean(e.checked))} />
        <label htmlFor={`${idPrefix}-aktiv`} style={{ fontSize: '0.85rem' }}>
          Kanal aktiv
        </label>
      </div>

      {fields.map(renderField)}

      {hasSecret && (
      <div>
        <label htmlFor={`${idPrefix}-geheimnis`} style={labelStyle}>
          {secretLabel} {channel?.has_geheimnis ? '(gesetzt)' : '(nicht gesetzt)'}
        </label>
        <Password
          inputId={`${idPrefix}-geheimnis`}
          value={geheimnis}
          onChange={(e) => setGeheimnis(e.target.value)}
          feedback={false}
          toggleMask
          autoComplete="new-password"
          placeholder={channel?.has_geheimnis ? 'leer = unverändert' : 'optional'}
          style={{ width: '100%' }}
          inputStyle={{ width: '100%' }}
        />
        <small className="text-600">Wird verschlüsselt gespeichert und nie wieder angezeigt.</small>
        {channel?.has_geheimnis && (
          <div className="flex align-items-center gap-2 mt-2">
            <Checkbox
              inputId={`${idPrefix}-geheimnis-loeschen`}
              checked={geheimnisLoeschen}
              onChange={(e) => setGeheimnisLoeschen(Boolean(e.checked))}
              disabled={Boolean(geheimnis.trim())}
            />
            <label htmlFor={`${idPrefix}-geheimnis-loeschen`} style={{ fontSize: '0.85rem' }}>
              {secretLabel} entfernen
            </label>
          </div>
        )}
      </div>
      )}

      <fieldset style={{ border: '1px solid var(--surface-border)', borderRadius: 8, padding: '0.6rem 0.9rem' }}>
        <legend style={{ fontWeight: 600, fontSize: '0.85rem' }}>Gruppen</legend>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.45rem' }}>
          {NOTIFICATION_GROUPS.map((group) => (
            <div key={group.value} className="flex align-items-center gap-2">
              <Checkbox
                inputId={`${idPrefix}-gruppe-${group.value}`}
                checked={gruppen.includes(group.value)}
                onChange={(e) => toggleGroup(group.value, Boolean(e.checked))}
              />
              <label htmlFor={`${idPrefix}-gruppe-${group.value}`} style={{ fontSize: '0.85rem' }}>
                {group.label} <span className="text-600">({group.hint})</span>
              </label>
            </div>
          ))}
        </div>
      </fieldset>

      <fieldset style={{ border: '1px solid var(--surface-border)', borderRadius: 8, padding: '0.6rem 0.9rem' }}>
        <legend style={{ fontWeight: 600, fontSize: '0.85rem' }}>Ruhezeit (optional)</legend>
        <div className="flex flex-wrap gap-3">
          <div>
            <label htmlFor={`${idPrefix}-von`} style={labelStyle}>
              Von
            </label>
            <InputText id={`${idPrefix}-von`} type="time" value={von} onChange={(e) => setVon(e.target.value)} />
          </div>
          <div>
            <label htmlFor={`${idPrefix}-bis`} style={labelStyle}>
              Bis
            </label>
            <InputText id={`${idPrefix}-bis`} type="time" value={bis} onChange={(e) => setBis(e.target.value)} />
          </div>
          <div style={{ minWidth: '14rem' }}>
            <label htmlFor={`${idPrefix}-modus`} style={labelStyle}>
              Meldungen in der Ruhezeit
            </label>
            <Dropdown
              inputId={`${idPrefix}-modus`}
              value={modus}
              options={QUIET_MODE_OPTIONS}
              optionLabel="label"
              optionValue="value"
              onChange={(e) => setModus(e.value as NotificationQuietMode)}
              style={{ width: '100%' }}
            />
          </div>
        </div>
        <small className="text-600">Beide leer = keine Ruhezeit. Zeiten in der Zeitzone der Installation.</small>
      </fieldset>

      {error && <Message severity="error" text={error} />}
      <div className="flex justify-content-end gap-2">
        <Button type="button" label="Abbrechen" severity="secondary" outlined onClick={onCancel} disabled={busy} />
        <Button type="button" label="Kanal speichern" icon="pi pi-save" onClick={submit} loading={busy} />
      </div>
    </div>
  );
}

const POLL_MS = 1500;
const POLL_MAX = 60;

/** Testknopf mit Ergebnis: startet den Test im Hintergrund und fragt per Polling nach. */
function ChannelTestButton({ channel }: { channel: NotificationChannel }) {
  const notify = useNotify();
  const [state, setState] = useState<NotificationTestState | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  const poll = useCallback(
    (round: number) => {
      timer.current = setTimeout(async () => {
        try {
          const next = await api.getNotificationTest(channel.id);
          setState(next);
          if (next.status === 'RUNNING' && round < POLL_MAX) poll(round + 1);
        } catch (err) {
          setState({ status: 'FAILED', fehler: errorText(err), gestartet_at: null, beendet_at: null });
        }
      }, POLL_MS);
    },
    [channel.id],
  );

  const start = async () => {
    try {
      const next = await api.startNotificationTest(channel.id);
      setState(next);
      if (next.status === 'RUNNING') poll(1);
    } catch (err) {
      notify.error(errorText(err), 'Testnachricht');
    }
  };

  const running = state?.status === 'RUNNING';
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.35rem', alignItems: 'flex-start' }}>
      <Button
        type="button"
        label="Testnachricht senden"
        icon="pi pi-send"
        size="small"
        outlined
        onClick={start}
        loading={running}
        disabled={!channel.verfuegbar}
      />
      {state?.status === 'SENT' && <Message severity="success" text="Testnachricht gesendet." />}
      {state?.status === 'FAILED' && <Message severity="error" text={state.fehler || 'Test fehlgeschlagen.'} />}
    </div>
  );
}

function DeliveriesDialog({ channel, onHide }: { channel: NotificationChannel | null; onHide: () => void }) {
  const notify = useNotify();
  const [rows, setRows] = useState<NotificationDeliveryRow[]>([]);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    if (!channel) return;
    setLoading(true);
    try {
      setRows(await api.listNotificationDeliveries(channel.id));
    } catch (err) {
      notify.error(errorText(err), 'Zustellprotokoll');
    } finally {
      setLoading(false);
    }
  }, [channel, notify]);

  useEffect(() => {
    if (channel) void load();
    else setRows([]);
  }, [channel, load]);

  return (
    <Dialog
      header={channel ? `Letzte Zustellungen – ${channel.name}` : ''}
      visible={Boolean(channel)}
      onHide={onHide}
      style={{ width: 'min(960px, 96vw)' }}
    >
      <div className="flex justify-content-end mb-2">
        <Button type="button" label="Aktualisieren" icon="pi pi-refresh" size="small" text onClick={load} loading={loading} />
      </div>
      <DataTable value={rows} loading={loading} size="small" emptyMessage="Noch keine Zustellungen." dataKey="id">
        <Column header="Zeit" body={(r: NotificationDeliveryRow) => formatTime(r.created_at)} style={{ whiteSpace: 'nowrap' }} />
        <Column
          header="Status"
          body={(r: NotificationDeliveryRow) => (
            <Tag value={STATUS_LABEL[r.status] ?? r.status} severity={STATUS_SEVERITY[r.status] ?? 'info'} />
          )}
        />
        <Column header="Meldung" body={(r: NotificationDeliveryRow) => r.titel || `${r.art} ${r.code}`} />
        <Column field="gruppe" header="Gruppe" />
        <Column field="versuche" header="Versuche" />
        <Column header="Fehler / Hinweis" body={(r: NotificationDeliveryRow) => r.letzter_fehler || '–'} style={{ maxWidth: '22rem' }} />
      </DataTable>
    </Dialog>
  );
}

/**
 * Abschnitt „Benachrichtigungen“ (TW-416): Kanäle anlegen, ändern, löschen, testen und das Zustellprotokoll ansehen.
 * Nur Kanaltypen, deren Versender im Backend gemeldet ist, stehen zur Auswahl.
 */
export function NotificationChannelsSettings() {
  const notify = useNotify();
  const { currentUser } = useUser();
  const allowManageChannels = canManageSettings(currentUser.role);
  const [types, setTypes] = useState<NotificationChannelType[]>([]);
  const [channels, setChannels] = useState<NotificationChannel[]>([]);
  const [editing, setEditing] = useState<NotificationChannel | 'new' | null>(null);
  const [protocol, setProtocol] = useState<NotificationChannel | null>(null);

  const load = useCallback(async () => {
    try {
      const [nextTypes, nextChannels] = await Promise.all([
        api.listNotificationChannelTypes(),
        api.listNotificationChannels(),
      ]);
      setTypes(nextTypes);
      setChannels(nextChannels);
    } catch (err) {
      notify.error(errorText(err), 'Benachrichtigungen');
    }
  }, [notify]);

  // Die Kanalliste gibt das Backend nur ADMIN
  useEffect(() => {
    if (allowManageChannels) void load();
  }, [load, allowManageChannels]);

  const remove = (channel: NotificationChannel) =>
    confirmDialog({
      header: 'Kanal löschen?',
      message: `Kanal „${channel.name}“ samt Zustellprotokoll löschen?`,
      icon: 'pi pi-exclamation-triangle',
      acceptClassName: 'p-button-danger',
      acceptLabel: 'Ja, löschen',
      rejectLabel: 'Abbrechen',
      accept: async () => {
        try {
          await api.deleteNotificationChannel(channel.id);
          notify.info(`Kanal „${channel.name}“ gelöscht.`, 'Benachrichtigungen');
          await load();
        } catch (err) {
          notify.error(errorText(err), 'Kanal nicht gelöscht');
        }
      },
    });

  const typeLabel = (typ: string) => types.find((t) => t.typ === typ)?.label ?? typ;
  const groupLabels = (groups: NotificationGroup[]) =>
    NOTIFICATION_GROUPS.filter((g) => groups.includes(g.value)).map((g) => g.label).join(', ') || '–';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
      <ConfirmDialog />
      <div className="flex align-items-center justify-content-between gap-2">
        <strong style={{ fontSize: '0.95rem' }}>Kanäle</strong>
        {allowManageChannels && (
          <Button
            type="button"
            label="Kanal hinzufügen"
            icon="pi pi-plus"
            size="small"
            onClick={() => setEditing('new')}
            disabled={types.length === 0}
          />
        )}
      </div>
      {!allowManageChannels ? (
        <small className="text-600">Kanäle sieht und verwaltet nur ADMIN.</small>
      ) : channels.length === 0 ? (
        <small className="text-600">Noch kein Kanal angelegt.</small>
      ) : (
        channels.map((channel) => (
          <div
            key={channel.id}
            data-testid={`notification-channel-${channel.id}`}
            style={{ border: '1px solid var(--surface-border)', borderRadius: 8, padding: '0.75rem', display: 'flex', flexDirection: 'column', gap: '0.5rem' }}
          >
            <div className="flex flex-wrap align-items-center gap-2">
              <strong>{channel.name}</strong>
              <Tag value={typeLabel(channel.typ)} severity="info" />
              {!channel.aktiv && <Tag value="inaktiv" severity="secondary" />}
              {!channel.verfuegbar && <Tag value="Typ nicht verfügbar" severity="warning" />}
              <small className="text-600">Gruppen: {groupLabels(channel.gruppen)}</small>
              {channel.ruhezeit_von && channel.ruhezeit_bis && (
                <small className="text-600">
                  Ruhezeit {channel.ruhezeit_von}–{channel.ruhezeit_bis} (
                  {QUIET_MODE_OPTIONS.find((o) => o.value === channel.ruhezeit_modus)?.label})
                </small>
              )}
            </div>
            <div className="flex flex-wrap align-items-start gap-2">
              {allowManageChannels && <ChannelTestButton channel={channel} />}
              <Button type="button" label="Zustellungen" icon="pi pi-list" size="small" text onClick={() => setProtocol(channel)} />
              {allowManageChannels && (
                <>
                  <Button
                    type="button"
                    label="Bearbeiten"
                    icon="pi pi-pencil"
                    size="small"
                    text
                    onClick={() => setEditing(channel)}
                    disabled={!channel.verfuegbar}
                  />
                  <Button
                    type="button"
                    label="Löschen"
                    icon="pi pi-trash"
                    size="small"
                    text
                    severity="danger"
                    onClick={() => remove(channel)}
                  />
                </>
              )}
            </div>
          </div>
        ))
      )}

      <Dialog
        header={editing === 'new' ? 'Kanal hinzufügen' : editing ? `Kanal „${editing.name}“ bearbeiten` : ''}
        visible={editing !== null}
        onHide={() => setEditing(null)}
        style={{ width: 'min(640px, 96vw)' }}
      >
        {editing !== null && (
          <NotificationChannelForm
            types={types}
            channel={editing === 'new' ? null : editing}
            onCancel={() => setEditing(null)}
            onSaved={() => {
              setEditing(null);
              void load();
            }}
          />
        )}
      </Dialog>
      <DeliveriesDialog channel={protocol} onHide={() => setProtocol(null)} />
    </div>
  );
}
