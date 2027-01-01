import React from 'react';
import { Dialog } from 'primereact/dialog';
import { Button } from 'primereact/button';

interface CancelRunConfirmDialogProps {
  visible: boolean;
  loading?: boolean;
  runTitle?: string;
  onCancel: () => void;
  onConfirm: () => void;
}

/**
 * Bestätigungsdialog für das Abbrechen eines laufenden KI-Laufs auf dem Worker (TW-572).
 * Kein natives window.confirm; wiederverwendbar in Task-Detail und Runlog.
 */
export const CancelRunConfirmDialog: React.FC<CancelRunConfirmDialogProps> = ({
  visible,
  loading = false,
  runTitle,
  onCancel,
  onConfirm,
}) => (
  <Dialog
    header="KI-Lauf abbrechen?"
    visible={visible}
    style={{ width: '460px', maxWidth: '94vw' }}
    modal
    closable={!loading}
    onHide={() => {
      if (!loading) onCancel();
    }}
    footer={
      <div className="flex flex-wrap justify-content-end gap-2">
        <Button
          type="button"
          label="Weiterlaufen lassen"
          className="p-button-text"
          disabled={loading}
          onClick={onCancel}
        />
        <Button
          type="button"
          label="Lauf abbrechen"
          icon="pi pi-stop-circle"
          severity="danger"
          loading={loading}
          data-testid="confirm-cancel-run-btn"
          onClick={onConfirm}
        />
      </div>
    }
  >
    <div className="flex align-items-start gap-3 text-sm text-700">
      <i className="pi pi-exclamation-triangle text-orange-500 text-2xl mt-1" aria-hidden="true" />
      <div className="flex flex-column gap-2">
        <p className="m-0">
          Soll der laufende KI-Lauf{runTitle ? ` „${runTitle}“` : ''} auf dem Worker wirklich abgebrochen werden?
        </p>
        <p className="m-0 text-xs text-600">
          Der Worktree bleibt erhalten (keine Änderungen werden verworfen) und der Task bleibt in seinem aktuellen
          Status. Ein laufender Automatiklauf hält mit Grund an.
        </p>
      </div>
    </div>
  </Dialog>
);
