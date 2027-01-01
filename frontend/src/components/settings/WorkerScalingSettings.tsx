import { useEffect, useState } from 'react';
import { InputNumber } from 'primereact/inputnumber';
import { InputSwitch } from 'primereact/inputswitch';
import { Message } from 'primereact/message';
import { api } from '../../api/client';
import type { WorkerScalingOverview } from '../../types';
import { SettingsCard, useSettingsForm } from './settingsForm';

function ScalingState({ overview }: { overview: WorkerScalingOverview }) {
  return (
    <div className="flex flex-column gap-2">
      {!overview.token_set && (
        <Message severity="warn" text="Die Abfrage ist gesperrt: Beim Backend fehlt die Umgebungsvariable KIKOKON_SCALING_TOKEN." />
      )}
      {overview.error && (
        <Message severity="error" text={`Kein Wert für den Cluster: ${overview.error} Er lässt die Worker dann, wie sie sind.`} />
      )}
      {overview.warnings.map((warning) => <Message key={warning} severity="warn" text={warning} />)}
      {overview.workers.length > 0 && (
        <ul className="m-0 pl-3" aria-label="Werte für den Cluster">
          {overview.workers.map((worker) => (
            <li key={worker.id} style={{ overflowWrap: 'anywhere' }}>
              {worker.name}: {worker.value === 1 ? 'bleibt an' : 'darf aus'} (<code>{worker.key}</code> = {worker.value})
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Automatisches Skalieren (TW-768). KIKokon rechnet nur, ein- und ausschalten muss der Cluster. */
export function WorkerScalingSettings() {
  const { form, setForm, settings, workers } = useSettingsForm();
  const [overview, setOverview] = useState<WorkerScalingOverview | null>(null);
  const [loadError, setLoadError] = useState('');
  const active = settings.worker_scaling_enabled ?? false;
  const pollingSeconds = settings.ui_polling_seconds;

  useEffect(() => {
    if (!active) {
      setOverview(null);
      setLoadError('');
      return;
    }
    let current = true;
    const load = () => {
      api.getWorkerScaling().then((result) => {
        if (!current) return;
        setOverview(result);
        setLoadError('');
      }).catch((err) => {
        if (current) setLoadError(err instanceof Error ? err.message : 'Stand des Skalierens nicht abrufbar.');
      });
    };
    load();
    const timer = setInterval(load, Math.max(5, pollingSeconds) * 1000);
    return () => { current = false; clearInterval(timer); };
  }, [active, pollingSeconds, settings.worker_scaling_min, settings.worker_scaling_max]);

  const minimum = form.worker_scaling_min ?? 1;
  const maximum = form.worker_scaling_max ?? 1;
  const limitError = workers && maximum > workers.length
    ? `Eingetragene Worker: ${workers.length}. Die Höchstzahl darf nicht darüber liegen.`
    : minimum > maximum ? 'Die Mindestzahl darf nicht über der Höchstzahl liegen.' : '';

  return (
    <SettingsCard title="Automatisches Skalieren" subTitle="Nur für Worker, die ein Cluster ein- und ausschaltet">
      <div>
        <div className="flex align-items-center gap-2">
          <InputSwitch inputId="worker_scaling_enabled" checked={form.worker_scaling_enabled ?? false}
            onChange={(e) => setForm((prev) => ({ ...prev, worker_scaling_enabled: Boolean(e.value) }))} />
          <label htmlFor="worker_scaling_enabled">Worker automatisch skalieren</label>
        </div>
        <small>
          KIKokon leert überzählige Worker und meldet dem Cluster je Worker, ob er gebraucht wird. Von Hand geleerte
          oder ausgeschaltete Worker bleiben, wie sie sind. Beim Ausschalten kehren automatisch geleerte Worker in den
          Normalbetrieb zurück.
        </small>
      </div>
      <div className="grid">
        <div className="col-12 md:col-6">
          <label htmlFor="worker_scaling_min" className="block mb-1">Mindestzahl der Worker</label>
          <InputNumber inputId="worker_scaling_min" value={minimum} min={1} useGrouping={false} className="w-full"
            inputClassName="w-full"
            onValueChange={(e) => setForm((prev) => ({ ...prev, worker_scaling_min: e.value ?? 1 }))} />
        </div>
        <div className="col-12 md:col-6">
          <label htmlFor="worker_scaling_max" className="block mb-1">Höchstzahl der Worker</label>
          <InputNumber inputId="worker_scaling_max" value={maximum} min={1} useGrouping={false} className="w-full"
            inputClassName="w-full"
            onValueChange={(e) => setForm((prev) => ({ ...prev, worker_scaling_max: e.value ?? 1 }))} />
        </div>
      </div>
      <small>Worker mit Arbeit oder ungesicherten Änderungen bleiben auch über der Höchstzahl an.</small>
      {limitError && <Message severity={form.worker_scaling_enabled ? 'error' : 'info'} text={limitError} />}
      {loadError && <Message severity="error" text={loadError} />}
      {overview && <ScalingState overview={overview} />}
    </SettingsCard>
  );
}
