import { useState } from 'react';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { InputNumber } from 'primereact/inputnumber';
import { Tag } from 'primereact/tag';
import { api } from '../../api/client';
import { useActiveProject } from '../../context/ProjectContext';
import { MaintenanceCard } from '../Maintenance';
import { WriteProtectionSettings } from '../WriteProtectionSettings';
import { SavesDirectly, useSettingsForm } from './settingsForm';

export function SecuritySettings() {
  const { form, setForm, lockReason, setFeedback } = useSettingsForm();
  const { projects, refreshProjects } = useActiveProject();
  const [togglingSelfPause, setTogglingSelfPause] = useState(false);

  const selfProject =
    projects.find((p) => p.is_self) ||
    projects.find((p) => p.name.toLowerCase().includes('kikokon'));

  const handleToggleSelfPause = async () => {
    if (!selfProject || togglingSelfPause) return;
    setTogglingSelfPause(true);
    setFeedback(null);
    try {
      const res = await api.toggleProjectPause(selfProject.id);
      refreshProjects();
      setFeedback({
        severity: 'success',
        text: res.is_paused
          ? 'Sicherheitsschalter aktiviert: Weiterentwicklung an KIKokon selbst ist pausiert.'
          : 'Sicherheitsschalter deaktiviert: Weiterentwicklung an KIKokon ist wieder freigegeben.',
      });
    } catch (err: any) {
      setFeedback({
        severity: 'error',
        text: err?.message || 'Status des Sicherheitsschalters konnte nicht geändert werden.',
      });
    } finally {
      setTogglingSelfPause(false);
    }
  };

  return (
    <>
      <Card title="Lokale Anmeldung und Einrichtungscode">
        <p>Nach zu vielen Fehlversuchen ist die nächste Prüfung erst im nächsten Zeitfenster möglich.</p>
        <div className="flex flex-wrap gap-3">
          {([
            ['login_address_limit', 'Versuche je Adresse', 1, 300],
            ['login_pair_limit', 'Versuche je Konto und Adresse', 1, 50],
            ['login_window_seconds', 'Zeitfenster (Sekunden)', 5, 60],
          ] as const).map(([name, label, min, max]) => (
            <div key={name} className="flex flex-column gap-1">
              <label htmlFor={name}>{label}</label>
              <InputNumber
                inputId={name} value={form[name]} min={min} max={max} allowEmpty={false}
                onValueChange={(e) => setForm((prev) => ({ ...prev, [name]: e.value ?? prev[name] }))}
              />
            </div>
          ))}
        </div>
      </Card>
      <SavesDirectly />
      <MaintenanceCard />
      {selfProject && (
        <Card
          style={{
            borderRadius: '10px',
            border: selfProject.is_paused ? '1px solid #ef4444' : '1px solid #dfe1e6',
            background: selfProject.is_paused ? 'var(--red-50)' : 'var(--surface-card)',
          }}
        >
          <div className="flex flex-wrap align-items-center justify-content-between gap-3">
            <div className="flex flex-column gap-1" style={{ maxWidth: '720px' }}>
              <div className="flex align-items-center gap-2">
                <i
                  className={`pi ${selfProject.is_paused ? 'pi-lock text-red-600' : 'pi-shield text-purple-600'}`}
                  style={{ fontSize: '1.1rem' }}
                />
                <span className="font-bold text-900">
                  Sicherheitsschalter: Weiterentwicklung an {selfProject.name}
                </span>
                <Tag
                  value={selfProject.is_paused ? 'PAUSIERT (Not-Aus aktiv)' : 'AKTIV'}
                  severity={selfProject.is_paused ? 'danger' : 'success'}
                />
              </div>
              <span className="text-xs text-700 line-height-3">
                Pausiert alle automatischen KI-Umsetzungen, Code-Generierungen, Doku-Läufe und Freigabe-Gates für
                KIKokon selbst. Der laufende Betrieb und andere Projekte bleiben unberührt.
              </span>
            </div>
            <Button
              type="button"
              icon={selfProject.is_paused ? 'pi pi-play' : 'pi pi-pause'}
              label={selfProject.is_paused ? 'Weiterentwicklung fortsetzen' : 'Weiterentwicklung pausieren'}
              severity={selfProject.is_paused ? 'success' : 'danger'}
              outlined={!selfProject.is_paused}
              loading={togglingSelfPause}
              onClick={handleToggleSelfPause}
            />
          </div>
        </Card>
      )}

      <WriteProtectionSettings profileLockedReason={lockReason('write_protection')} />
    </>
  );
}
