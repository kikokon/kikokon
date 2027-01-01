import type { ChangeEvent } from 'react';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Checkbox } from 'primereact/checkbox';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { useActiveProject } from '../../context/ProjectContext';
import { basePath } from '../../utils/basePath';
import { BRAND_IMAGE_MAX_BYTES, DEFAULT_BRAND, isHexColor } from '../../utils/branding';
import { NotificationChannelsSettings } from '../NotificationChannelsSettings';
import { RoadmapDraftPanel } from '../RoadmapDraftPanel';
import { RoadmapPreviewPanel } from '../RoadmapPreviewPanel';
import { useSettingsForm } from './settingsForm';

/** Unter einem Unterpfad: Fehlt er in der Basis-URL, führen Links in Meldungen an KIKokon vorbei. */
function missesBasePath(url: string): boolean {
  if (!basePath()) return false;
  try {
    return new URL(url.trim()).pathname.replace(/\/+$/, '') !== basePath();
  } catch {
    return true;
  }
}

export function PresentationSettings() {
  const { form, setForm, setFeedback } = useSettingsForm();
  const { activeProjectId, activeProject } = useActiveProject();

  const handleBrandImage = (field: 'brand_logo_data_url' | 'brand_mark_data_url') => (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    if (!/^image\/(png|jpeg|webp|svg\+xml)$/.test(file.type)) {
      setFeedback({ severity: 'error', text: 'Bitte ein PNG-, JPG-, WebP- oder SVG-Bild wählen.' });
      return;
    }
    if (file.size > BRAND_IMAGE_MAX_BYTES) {
      setFeedback({ severity: 'error', text: 'Das Bild ist größer als 500 KB. Bitte eine kleinere Datei wählen.' });
      return;
    }
    const reader = new FileReader();
    reader.onload = () => setForm((prev) => ({ ...prev, [field]: String(reader.result || '') }));
    reader.readAsDataURL(file);
  };

  return (
    <>
      <Card
        title="Benachrichtigungen"
        subTitle="Meldungen, wenn ein Automatik- oder KI-Lauf ohne Menschen nicht weiterkommt"
        style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          <div className="flex align-items-start gap-2">
            <Checkbox
              inputId="notify_enabled"
              checked={form.notify_enabled ?? false}
              onChange={(e) => setForm((prev) => ({ ...prev, notify_enabled: Boolean(e.checked) }))}
            />
            <label htmlFor="notify_enabled" style={{ fontSize: '0.85rem' }}>
              <strong>Benachrichtigungen senden (Hauptschalter)</strong>
              <br />
              Halts, Rückfragen und das Ende eines Halts gehen im Hintergrund an die aktiven Kanäle.
              Ein Versandfehler hält keinen Lauf auf.
            </label>
          </div>
          <div>
            <label htmlFor="notify_base_url" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Basis-URL für Links in Meldungen
            </label>
            <InputText
              id="notify_base_url"
              value={form.notify_base_url ?? ''}
              onChange={(e) => setForm((prev) => ({ ...prev, notify_base_url: e.target.value }))}
              maxLength={300}
              placeholder={`z. B. https://kikokon.example.org${basePath()}`}
              style={{ width: '100%' }}
            />
            {missesBasePath(form.notify_base_url ?? '') && (
              <small className="text-600">
                KIKokon läuft hier unter einem Unterpfad. Trage {window.location.origin + basePath()} ein, sonst führen Links in Meldungen ins Leere.
              </small>
            )}
          </div>
          <div>
            <label htmlFor="notify_instance_name" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Name dieser Installation (optional)
            </label>
            <InputText
              id="notify_instance_name"
              value={form.notify_instance_name ?? ''}
              onChange={(e) => setForm((prev) => ({ ...prev, notify_instance_name: e.target.value }))}
              maxLength={80}
              placeholder="z. B. Heimserver"
              style={{ width: '100%' }}
            />
            <small className="text-600">Leer = Produktname. Steht in jeder Meldung, damit mehrere Installationen unterscheidbar sind.</small>
          </div>
          <div>
            <label htmlFor="notify_webhook_allowed_hosts" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Erlaubte Webhook-Hosts (einer je Zeile)
            </label>
            <InputTextarea
              id="notify_webhook_allowed_hosts"
              value={form.notify_webhook_allowed_hosts ?? ''}
              onChange={(e) => setForm((prev) => ({ ...prev, notify_webhook_allowed_hosts: e.target.value }))}
              rows={3}
              maxLength={4000}
              placeholder="z. B. ntfy.example.org"
              style={{ width: '100%' }}
            />
            <small className="text-600">
              Webhook-Kanäle senden nur an diese Hosts, nur per https und ohne Weiterleitungen. Leer = Webhook-Kanäle sind nicht nutzbar.
              Nur ein Eintrag mit http:// davor (z. B. http://nodered.example.org) erlaubt für diesen Host auch http.
            </small>
          </div>
          <div>
            <label htmlFor="notify_webpush_contact" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Kontakt für Web-Push (mailto: oder https://)
            </label>
            <InputText
              id="notify_webpush_contact"
              value={form.notify_webpush_contact ?? ''}
              onChange={(e) => setForm((prev) => ({ ...prev, notify_webpush_contact: e.target.value }))}
              maxLength={200}
              placeholder="z. B. mailto:betrieb@example.org"
              style={{ width: '100%' }}
            />
            <small className="text-600">
              Pflicht für Web-Push: Die Push-Dienste der Browser (Google, Apple, Mozilla, Microsoft) melden sich hier bei Problemen.
            </small>
          </div>
          <div>
            <label htmlFor="notify_webpush_allowed_hosts" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Erlaubte Push-Dienste für Web-Push (einer je Zeile)
            </label>
            <InputTextarea
              id="notify_webpush_allowed_hosts"
              value={form.notify_webpush_allowed_hosts ?? ''}
              onChange={(e) => setForm((prev) => ({ ...prev, notify_webpush_allowed_hosts: e.target.value }))}
              rows={4}
              maxLength={4000}
              placeholder="z. B. fcm.googleapis.com"
              style={{ width: '100%' }}
            />
            <small className="text-600">
              Geräte lassen sich nur mit Push-Adressen dieser Hosts anmelden, gesendet wird nur per https. *.domain erlaubt alle Unterdomains
              (z. B. *.notify.windows.com). Ab Werk: Chrome/Android, Safari/iPhone, Firefox und Edge/Windows.
            </small>
          </div>
          <small className="text-600">
            Hauptschalter, Basis-URL, Name, Webhook-Hosts und Web-Push-Angaben werden mit „Änderungen speichern“ übernommen; Kanäle speichern sofort. Eigene Geräte stehen unter „Meine Geräte“.
            Die Testnachricht nutzt den gespeicherten Stand.
          </small>
          <NotificationChannelsSettings />
        </div>
      </Card>

      <Card
        title="Erscheinungsbild"
        subTitle="Produktname, Farben, Logo und Favicon für diese Installation"
        style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          <div>
            <label htmlFor="brand_product_name" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Produktname (Browser-Tab)
            </label>
            <InputText
              id="brand_product_name"
              value={form.brand_product_name ?? ''}
              onChange={(e) => setForm((prev) => ({ ...prev, brand_product_name: e.target.value }))}
              placeholder={`z. B. ${DEFAULT_BRAND.productName}`}
              style={{ width: '100%' }}
            />
          </div>

          {([
            ['brand_primary_color', 'Primärfarbe (Buttons, Navigation)', DEFAULT_BRAND.primaryColor],
            ['brand_accent_color', 'Akzentfarbe (Hervorhebungen)', DEFAULT_BRAND.accentColor],
          ] as const).map(([field, label, fallback]) => {
            const value = form[field] ?? '';
            const valid = isHexColor(value);
            return (
              <div key={field}>
                <label htmlFor={field} style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                  {label}
                </label>
                <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
                  <input
                    type="color"
                    className="tw-touch-target"
                    aria-label={`${label} auswählen`}
                    value={valid ? value : fallback}
                    onChange={(e) => setForm((prev) => ({ ...prev, [field]: e.target.value.toUpperCase() }))}
                    style={{ width: '2.75rem', height: '2.5rem', padding: 0, border: '1px solid var(--surface-border)', borderRadius: '6px', background: 'none', cursor: 'pointer' }}
                  />
                  <InputText
                    id={field}
                    value={value}
                    onChange={(e) => setForm((prev) => ({ ...prev, [field]: e.target.value.trim() }))}
                    placeholder={`z. B. ${fallback}`}
                    invalid={!!value && !valid}
                    style={{ flex: 1, fontFamily: 'monospace' }}
                  />
                  <Button
                    type="button"
                    icon="pi pi-undo"
                    className="p-button-text"
                    tooltip="Standardfarbe"
                    aria-label="Standardfarbe verwenden"
                    onClick={() => setForm((prev) => ({ ...prev, [field]: fallback }))}
                  />
                </div>
                {!!value && !valid && (
                  <small style={{ color: 'var(--status-error)' }}>Bitte als Hex-Wert angeben, z. B. {fallback}.</small>
                )}
              </div>
            );
          })}

          {([
            ['brand_logo_data_url', 'Logo (Seitenleiste, Querformat)', DEFAULT_BRAND.logoUrl],
            ['brand_mark_data_url', 'Favicon / App-Symbol (quadratisch)', DEFAULT_BRAND.markUrl],
          ] as const).map(([field, label, fallback]) => {
            const custom = form[field] || '';
            const inputId = `${field}_file`;
            return (
              <div key={field}>
                <label htmlFor={inputId} style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                  {label}
                </label>
                <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
                  <div
                    style={{
                      width: field === 'brand_logo_data_url' ? '180px' : '48px',
                      height: '48px',
                      border: '1px solid var(--surface-border)',
                      borderRadius: '6px',
                      background: 'var(--surface-card)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      padding: '4px',
                    }}
                  >
                    <img src={custom || fallback} alt="" style={{ maxWidth: '100%', maxHeight: '100%', objectFit: 'contain' }} />
                  </div>
                  <input
                    id={inputId}
                    type="file"
                    className="tw-touch-target"
                    accept="image/png,image/jpeg,image/webp,image/svg+xml"
                    onChange={handleBrandImage(field)}
                    style={{ fontSize: '0.8rem', maxWidth: '100%' }}
                  />
                  {custom && (
                    <Button
                      type="button"
                      label="Standard verwenden"
                      icon="pi pi-times"
                      className="p-button-text p-button-sm"
                      onClick={() => setForm((prev) => ({ ...prev, [field]: '' }))}
                    />
                  )}
                </div>
              </div>
            );
          })}

          <div style={{ fontSize: '0.8rem', color: 'var(--text-color-secondary)' }}>
            Bilder bis 500 KB (PNG, JPG, WebP oder SVG). Änderungen werden nach dem Speichern für alle sofort sichtbar.
          </div>
        </div>
      </Card>

      <Card
        title="Öffentliche Roadmap"
        subTitle="ROADMAP.md aus freigegebenen Tasks und Releases (nur Anwendungen mit Freigabe)"
        style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          <div>
            <label htmlFor="public_roadmap_intro" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Einleitung (optional)
            </label>
            <InputTextarea
              id="public_roadmap_intro"
              value={form.public_roadmap_intro ?? ''}
              onChange={(e) => setForm((prev) => ({ ...prev, public_roadmap_intro: e.target.value }))}
              rows={2}
              maxLength={2000}
              placeholder="z. B. Hier steht, woran gerade gearbeitet wird."
              style={{ width: '100%' }}
            />
          </div>
          <div>
            <label htmlFor="public_roadmap_blocklist" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Sperrwörter (eines je Zeile)
            </label>
            <InputTextarea
              id="public_roadmap_blocklist"
              value={form.public_roadmap_blocklist ?? ''}
              onChange={(e) => setForm((prev) => ({ ...prev, public_roadmap_blocklist: e.target.value }))}
              rows={4}
              placeholder="z. B. Namen von Personen, Firmen oder Kundenanwendungen"
              style={{ width: '100%' }}
            />
            <small className="text-600">
              Vor dem Schreiben prüft ein Filter auf private IPs, interne Hostnamen (z. B. *.local, Stage- und Forgejo-Adressen),
              diese Wörter und die Namen nicht freigegebener Anwendungen. Ein Treffer bricht ab und zeigt die Stelle.
            </small>
          </div>
          <div>
            <label htmlFor="public_text_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Zeitlimit für „Öffentlichen Text vorschlagen“ (Minuten)
            </label>
            <InputNumber
              inputId="public_text_timeout_minutes"
              value={form.public_text_timeout_minutes ?? 10}
              onValueChange={(e) => setForm((prev) => ({ ...prev, public_text_timeout_minutes: e.value ?? 10 }))}
              min={2}
              max={60}
              style={{ width: '100%' }}
              inputStyle={{ width: '100%' }}
            />
          </div>
          <RoadmapPreviewPanel />
          <small className="text-600">
            Die Vorschau nutzt den gespeicherten Stand der Einstellungen. Für den öffentlichen Export siehe README (export_roadmap).
          </small>
          <h4 className="m-0 mt-3">Roadmap-Entwurf (docs/roadmap.md)</h4>
          <RoadmapDraftPanel projectId={activeProjectId} projectName={activeProject?.name} />
        </div>
      </Card>
    </>
  );
}
