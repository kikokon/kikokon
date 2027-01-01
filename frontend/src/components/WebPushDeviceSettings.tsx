import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { useSettings } from '../context/SettingsContext';
import type { NotificationGroup, WebPushConfig, WebPushDevice } from '../types';
import {
  currentSubscription,
  subscribeThisDevice,
  suggestDeviceName,
  unsubscribeThisDevice,
  webPushSupport,
  type WebPushSupport,
} from '../utils/webPush';
import { NOTIFICATION_GROUPS } from './NotificationChannelsSettings';

const DEFAULT_GROUPS = NOTIFICATION_GROUPS.filter((g) => g.standard).map((g) => g.value);
const TEST_POLL_MS = 1500;
const TEST_POLL_MAX = 20;
const labelStyle = { display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' } as const;
// ApiError (status, detail) ohne Klassenprüfung erkennen, damit die Komponente auch mit gemocktem Client läuft
const apiStatus = (err: unknown) => (err && typeof err === 'object' && 'status' in err ? Number((err as { status: unknown }).status) : 0);
const errorText = (err: unknown) => {
  if (err && typeof err === 'object' && 'detail' in err && (err as { detail: unknown }).detail) return String((err as { detail: unknown }).detail);
  return err instanceof Error ? err.message : String(err);
};
const formatTime = (iso: string | null) => (iso ? new Date(iso).toLocaleString('de-DE') : '–');

/**
 * Einstellungen > Meine Einstellungen > „Meine Geräte“ (TW-417): Web-Push für jeden angemeldeten Benutzer.
 * Anmelden/Abmelden, Gerätename, Gruppen, Ruhezeit (verwerfen) und Testnachricht (Hintergrund + Polling).
 */
export function WebPushDeviceSettings() {
  const notify = useNotify();
  const { settings } = useSettings();
  const product = settings.brand_product_name || 'die App';
  const [support] = useState<WebPushSupport>(() => webPushSupport());
  const [config, setConfig] = useState<WebPushConfig | null>(null);
  const [devices, setDevices] = useState<WebPushDevice[]>([]);
  const [endpoint, setEndpoint] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [name, setName] = useState('');
  const [gruppen, setGruppen] = useState<NotificationGroup[]>(DEFAULT_GROUPS);
  const [von, setVon] = useState('');
  const [bis, setBis] = useState('');
  const [testing, setTesting] = useState(false);
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const thisDevice = endpoint ? devices.find((d) => d.endpoint === endpoint) ?? null : null;
  const otherDevices = devices.filter((d) => d !== thisDevice);

  const fillForm = (device: WebPushDevice | null) => {
    setName(device?.geraetename ?? '');
    setGruppen(device?.gruppen ?? DEFAULT_GROUPS);
    setVon(device?.ruhezeit_von ?? '');
    setBis(device?.ruhezeit_bis ?? '');
  };

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [cfg, list, sub] = await Promise.all([
        api.getWebPushConfig(),
        api.listWebPushDevices(),
        currentSubscription().catch(() => null),
      ]);
      setConfig(cfg);
      setDevices(list);
      setEndpoint(sub?.endpoint ?? null);
      fillForm(list.find((d) => d.endpoint === sub?.endpoint) ?? null);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    return () => {
      if (pollTimer.current) clearTimeout(pollTimer.current);
    };
  }, [load]);

  const toggleGroup = (group: NotificationGroup, checked: boolean) =>
    setGruppen((prev) => (checked ? [...prev.filter((g) => g !== group), group] : prev.filter((g) => g !== group)));

  const formData = () => ({
    geraetename: name.trim() || suggestDeviceName(),
    gruppen: NOTIFICATION_GROUPS.map((g) => g.value).filter((g) => gruppen.includes(g)),
    ruhezeit_von: von || null,
    ruhezeit_bis: bis || null,
  });

  const quietInvalid = Boolean(von) !== Boolean(bis);

  const subscribe = async () => {
    if (!config?.public_key) return;
    if (quietInvalid) {
      setError('Ruhezeit braucht Beginn und Ende (oder beide leer).');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const sub = await subscribeThisDevice(config.public_key);
      const device = await api.subscribeWebPushDevice({ ...sub, ...formData() });
      setEndpoint(sub.endpoint);
      setDevices((prev) => [device, ...prev.filter((d) => d.id !== device.id)]);
      fillForm(device);
      notify.success('Dieses Gerät erhält jetzt Meldungen.');
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    if (!thisDevice) return;
    if (quietInvalid) {
      setError('Ruhezeit braucht Beginn und Ende (oder beide leer).');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const device = await api.updateWebPushDevice(thisDevice.id, formData());
      setDevices((prev) => prev.map((d) => (d.id === device.id ? device : d)));
      fillForm(device);
      notify.success('Gerät gespeichert.');
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const removeDevice = async (device: WebPushDevice) => {
    setBusy(true);
    setError('');
    try {
      if (device === thisDevice) await unsubscribeThisDevice().catch(() => null);
      await api.deleteWebPushDevice(device.id).catch((err) => {
        if (apiStatus(err) !== 404) throw err;
      });
      setDevices((prev) => prev.filter((d) => d.id !== device.id));
      if (device === thisDevice) {
        setEndpoint(null);
        fillForm(null);
      }
      notify.success(device === thisDevice ? 'Dieses Gerät ist abgemeldet.' : 'Gerät entfernt.');
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const poll = useCallback((id: string, round: number) => {
    pollTimer.current = setTimeout(async () => {
      try {
        const device = await api.getWebPushDevice(id);
        setDevices((prev) => prev.map((d) => (d.id === id ? device : d)));
        if (device.test_status === 'RUNNING' && round < TEST_POLL_MAX) {
          poll(id, round + 1);
          return;
        }
        setTesting(false);
        if (device.test_status === 'SENT') notify.success('Testnachricht gesendet. Sie sollte gleich auf diesem Gerät erscheinen.');
        else setError(device.letzter_fehler || 'Testnachricht konnte nicht gesendet werden.');
      } catch (err) {
        setTesting(false);
        if (apiStatus(err) === 404) {
          setDevices((prev) => prev.filter((d) => d.id !== id));
          setError('Der Push-Dienst kennt dieses Gerät nicht mehr (abgelaufen). Bitte erneut anmelden.');
        } else {
          setError(errorText(err));
        }
      }
    }, TEST_POLL_MS);
  }, [notify]);

  const sendTest = async () => {
    if (!thisDevice) return;
    setTesting(true);
    setError('');
    try {
      const device = await api.testWebPushDevice(thisDevice.id);
      setDevices((prev) => prev.map((d) => (d.id === device.id ? device : d)));
      poll(device.id, 0);
    } catch (err) {
      setTesting(false);
      setError(errorText(err));
    }
  };

  const iphoneHint = (
    <small className="text-600">
      iPhone/iPad: Meldungen kommen nur, wenn {product} zum Home-Bildschirm hinzugefügt ist (Safari: Teilen &gt; „Zum
      Home-Bildschirm“, ab iOS 16.4). Danach {product} vom Home-Bildschirm aus öffnen und hier anmelden.
    </small>
  );

  let blocker = '';
  if (support === 'ios-home-screen') {
    blocker = `Auf iPhone/iPad bitte zuerst ${product} zum Home-Bildschirm hinzufügen und von dort öffnen.`;
  } else if (support === 'insecure') {
    blocker = 'Web-Push braucht eine HTTPS-Adresse.';
  } else if (support === 'unsupported') {
    blocker = 'Dieser Browser unterstützt keine Web-Push-Meldungen.';
  } else if (config && !config.verfuegbar) {
    blocker = config.hinweis || 'Web-Push ist in dieser Installation nicht eingeschaltet.';
  }

  return (
    <section
      aria-labelledby="webpush-device-title"
      style={{ border: '1px solid var(--surface-border)', borderRadius: 8, padding: '0.8rem 1rem', display: 'flex', flexDirection: 'column', gap: '0.8rem' }}
    >
      <div>
        <h4 id="webpush-device-title" style={{ margin: 0 }}>
          Dieses Gerät (Web-Push)
        </h4>
        <small className="text-600">Meldungen direkt aufs Handy oder in den Browser – für jeden angemeldeten Benutzer.</small>
      </div>
      {loading && <small className="text-600">Lädt …</small>}
      {!loading && blocker && <Message severity="info" text={blocker} />}
      {error && <Message severity="error" text={error} />}

      {!loading && !blocker && (
        <>
          <div className="flex align-items-center gap-2">
            <Tag value={thisDevice ? 'Angemeldet' : 'Nicht angemeldet'} severity={thisDevice ? 'success' : 'warning'} />
            {thisDevice && (
              <small className="text-600">
                Zuletzt zugestellt: {formatTime(thisDevice.zuletzt)}
                {thisDevice.letzter_fehler ? ` · Letzter Fehler: ${thisDevice.letzter_fehler}` : ''}
              </small>
            )}
          </div>
          <div>
            <label htmlFor="webpush-name" style={labelStyle}>
              Gerätename
            </label>
            <InputText
              id="webpush-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={80}
              placeholder={`z. B. ${suggestDeviceName()}`}
              style={{ width: '100%' }}
            />
          </div>
          <fieldset style={{ border: '1px solid var(--surface-border)', borderRadius: 8, padding: '0.6rem 0.9rem' }}>
            <legend style={{ fontWeight: 600, fontSize: '0.85rem' }}>Gruppen auf diesem Gerät</legend>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.45rem' }}>
              {NOTIFICATION_GROUPS.map((group) => (
                <div key={group.value} className="flex align-items-center gap-2">
                  <Checkbox
                    inputId={`webpush-gruppe-${group.value}`}
                    checked={gruppen.includes(group.value)}
                    onChange={(e) => toggleGroup(group.value, Boolean(e.checked))}
                  />
                  <label htmlFor={`webpush-gruppe-${group.value}`} style={{ fontSize: '0.85rem' }}>
                    {group.label} <span className="text-600">({group.hint})</span>
                  </label>
                </div>
              ))}
            </div>
          </fieldset>
          <div className="flex flex-wrap gap-3 align-items-end">
            <div>
              <label htmlFor="webpush-von" style={labelStyle}>
                Ruhezeit von
              </label>
              <InputText id="webpush-von" type="time" value={von} onChange={(e) => setVon(e.target.value)} />
            </div>
            <div>
              <label htmlFor="webpush-bis" style={labelStyle}>
                bis
              </label>
              <InputText id="webpush-bis" type="time" value={bis} onChange={(e) => setBis(e.target.value)} />
            </div>
            <small className="text-600" style={{ flex: '1 1 14rem' }}>
              In der Ruhezeit dieses Geräts werden Meldungen für dieses Gerät verworfen. Beide leer = keine Ruhezeit.
            </small>
          </div>
          <div className="flex flex-wrap gap-2">
            {thisDevice ? (
              <>
                <Button label="Speichern" icon="pi pi-save" onClick={save} disabled={busy} />
                <Button
                  label="Testnachricht"
                  icon="pi pi-send"
                  severity="secondary"
                  onClick={sendTest}
                  loading={testing}
                  disabled={busy || testing}
                />
                <Button
                  label="Abmelden"
                  icon="pi pi-bell-slash"
                  severity="danger"
                  outlined
                  onClick={() => removeDevice(thisDevice)}
                  disabled={busy}
                />
              </>
            ) : (
              <Button label="Dieses Gerät anmelden" icon="pi pi-bell" onClick={subscribe} loading={busy} disabled={busy} />
            )}
          </div>
        </>
      )}

      {otherDevices.length > 0 && (
        <div>
          <div style={labelStyle}>Weitere eigene Geräte</div>
          <ul style={{ margin: 0, paddingLeft: '1.1rem', display: 'flex', flexDirection: 'column', gap: '0.35rem' }}>
            {otherDevices.map((device) => (
              <li key={device.id} className="flex align-items-center gap-2 flex-wrap">
                <span>{device.geraetename || 'Gerät'}</span>
                <small className="text-600">
                  angemeldet {formatTime(device.angelegt)} · zuletzt {formatTime(device.zuletzt)}
                </small>
                <Button
                  icon="pi pi-trash"
                  text
                  severity="danger"
                  aria-label={`${device.geraetename || 'Gerät'} entfernen`}
                  onClick={() => removeDevice(device)}
                  disabled={busy}
                />
              </li>
            ))}
          </ul>
        </div>
      )}
      {iphoneHint}
    </section>
  );
}
