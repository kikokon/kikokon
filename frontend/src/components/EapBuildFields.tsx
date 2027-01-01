import { useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { InputText } from 'primereact/inputtext';
import { api } from '../api/client';
import type { EapBuild, EapScan } from '../types';

const defaults: EapBuild = { tool: 'gradle', java: 17, server: 'eap', version: '8.0' };
const failed: EapScan = { state: 'FAILED', message: 'Repo-Erkennung fehlgeschlagen.' };

export function EapBuildFields({ value, onChange, applicationId, disabled = false }: {
  value: EapBuild | null;
  onChange: (config: EapBuild | null) => void;
  applicationId?: string;
  disabled?: boolean;
}) {
  const [scan, setScan] = useState<EapScan>();
  const running = scan?.state === 'RUNNING';
  useEffect(() => {
    if (!running || !applicationId) return;
    let active = true;
    const timer = setTimeout(() => {
      api.getEapScan(applicationId).then(result => {
        if (active) setScan(result);
      }).catch(() => {
        if (active) setScan(failed);
      });
    }, 1500);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [applicationId, scan, running]);

  const selectClass = 'p-inputtext p-inputtext-sm w-full';
  return (
    <div>
      <label htmlFor="app-build-profile" className="block text-xs font-bold mb-1">Build-Profil</label>
      <select id="app-build-profile" className={selectClass} value={value ? 'bestand-eap' : ''}
        disabled={disabled}
        onChange={event => onChange(event.target.value ? defaults : null)}>
        <option value="">Projekt- oder Repo-Konfiguration</option>
        <option value="bestand-eap">Bestand EAP</option>
      </select>
      {disabled && (
        <small className="text-500 block mt-1">Nur Administratoren (ADMIN) dürfen das Build-Profil ändern.</small>
      )}
      {value && (
        <>
          <div className="grid mt-2">
            <label className="col-6 md:col-3">Build-Werkzeug
              <select className={selectClass} value={value.tool} disabled={disabled}
                onChange={event => onChange({ ...value, tool: event.target.value as EapBuild['tool'] })}>
                <option value="gradle">Gradle</option>
                <option value="maven">Maven</option>
              </select>
            </label>
            <label className="col-6 md:col-3">Java-Version
              <select className={selectClass} value={value.java} disabled={disabled}
                onChange={event => onChange({ ...value, java: Number(event.target.value) })}>
                {[8, 11, 17, 21].map(java => <option key={java}>{java}</option>)}
              </select>
            </label>
            <label className="col-6 md:col-3">Server
              <select className={selectClass} value={value.server} disabled={disabled}
                onChange={event => onChange({ ...value, server: event.target.value as EapBuild['server'], version: '' })}>
                <option value="eap">JBoss EAP</option>
                <option value="tomcat">Tomcat</option>
                <option value="wildfly">WildFly</option>
              </select>
            </label>
            <label className="col-6 md:col-3">Server-Version
              <InputText className={selectClass} required maxLength={20} pattern="[0-9]+\.[0-9]+(\.[0-9]+)?"
                disabled={disabled}
                placeholder={value.server === 'eap' ? '8.0 oder 7.4' : value.server === 'tomcat' ? '9.0' : 'z. B. 31.0'}
                value={value.version} onChange={event => onChange({ ...value, version: event.target.value })} />
            </label>
          </div>
          {value.server === 'wildfly' && <p role="alert">Risiko durch Abweichungen von der EAP-Laufzeit.</p>}
          {!disabled && (applicationId ? (
            <Button type="button" size="small" text loading={running} label="Aus Repo erkennen"
              onClick={() => {
                setScan({ state: 'RUNNING' });
                api.startEapScan(applicationId).then(setScan).catch(() => setScan(failed));
              }} />
          ) : <small>Für die Erkennung zuerst den Repo-Pfad speichern.</small>)}
          <div role="status">
            {running && 'Repo wird geprüft …'}
            {scan?.message}
            {!disabled && scan?.config && (
              <Button type="button" size="small" outlined
                label={`Übernehmen · ${scan.config.tool} · Java ${scan.config.java} · ${scan.config.server ?? 'Server offen'} ${scan.config.version ?? ''}`}
                onClick={() => {
                  onChange({ ...value, version: '', ...scan.config });
                  setScan(undefined);
                }} />
            )}
          </div>
        </>
      )}
    </div>
  );
}
