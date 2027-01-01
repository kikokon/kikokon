import React, { useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { Application, ApplicationLifecycleStatus, ApplicationServiceType } from '../types';
import { LIFECYCLE_OPTIONS, SERVICE_TYPE_OPTIONS } from '../utils/applications';

interface NewApplicationDialogProps {
  visible: boolean;
  onHide: () => void;
  onCreated: (application: Application) => void;
}

/** Kurzform zum Anlegen einer Anwendung aus einem anderen Dialog; alles Weitere pflegt die Seite „Anwendungen“. */
export const NewApplicationDialog: React.FC<NewApplicationDialogProps> = ({ visible, onHide, onCreated }) => {
  const notify = useNotify();
  const [name, setName] = useState('');
  const [serviceType, setServiceType] = useState<ApplicationServiceType>('APPLICATION');
  const [lifecycle, setLifecycle] = useState<ApplicationLifecycleStatus>('IN_DEVELOPMENT');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!visible) return;
    setName('');
    setServiceType('APPLICATION');
    setLifecycle('IN_DEVELOPMENT');
  }, [visible]);

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!name.trim() || saving) return;
    setSaving(true);
    try {
      const created = await api.createApplication({
        name: name.trim(),
        service_type: serviceType,
        lifecycle_status: lifecycle,
      });
      notify.success(`Anwendung „${created.name}“ im Katalog angelegt.`, 'Angelegt');
      onCreated(created);
      onHide();
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Speichern fehlgeschlagen.', 'Anwendung nicht gespeichert');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      header="Neue Anwendung anlegen"
      visible={visible}
      onHide={() => !saving && onHide()}
      style={{ width: 'min(92vw, 480px)' }}
      modal
    >
      <form onSubmit={handleSubmit} className="flex flex-column gap-3 pt-2">
        <div>
          <label htmlFor="new-app-name" className="block text-xs font-bold mb-1">Name *</label>
          <InputText
            id="new-app-name"
            className="w-full p-inputtext-sm"
            placeholder="z. B. Kundenportal"
            value={name}
            maxLength={150}
            onChange={(e) => setName(e.target.value)}
            required
            autoFocus
          />
        </div>
        <div>
          <label htmlFor="new-app-type" className="block text-xs font-bold mb-1">Typ</label>
          <Dropdown
            inputId="new-app-type"
            className="w-full p-inputtext-sm"
            value={serviceType}
            options={SERVICE_TYPE_OPTIONS}
            onChange={(e) => setServiceType(e.value)}
          />
        </div>
        <div>
          <label htmlFor="new-app-lifecycle" className="block text-xs font-bold mb-1">Lifecycle-Status</label>
          <Dropdown
            inputId="new-app-lifecycle"
            className="w-full p-inputtext-sm"
            value={lifecycle}
            options={LIFECYCLE_OPTIONS}
            onChange={(e) => setLifecycle(e.value)}
          />
        </div>
        <small className="text-500">
          Die Anwendung steht sofort im Katalog, auch wenn du das Projekt nicht speicherst. Weitere Angaben ergänzt du
          später unter „Anwendungen“.
        </small>
        <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
          <Button type="button" size="small" text label="Abbrechen" disabled={saving} onClick={onHide} />
          <Button type="submit" size="small" icon="pi pi-save" label="Anwendung anlegen" loading={saving} disabled={!name.trim()} />
        </div>
      </form>
    </Dialog>
  );
};
