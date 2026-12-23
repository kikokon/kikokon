import React, { useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { Button } from 'primereact/button';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { MarkdownViewer } from './MarkdownViewer';
import { AcceptanceProtocol } from '../types';

interface AcceptanceProtocolModalProps {
  visible: boolean;
  onHide: () => void;
  threadId: string;
  threadTitle: string;
  testerName?: string;
}

export const AcceptanceProtocolModal: React.FC<AcceptanceProtocolModalProps> = ({
  visible,
  onHide,
  threadId,
  threadTitle,
  testerName,
}) => {
  const notify = useNotify();
  const [protocol, setProtocol] = useState<AcceptanceProtocol | null>(null);
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState(false);

  const handleGenerate = async () => {
    setLoading(true);
    try {
      const res = await api.generateAcceptanceProtocol(threadId, testerName);
      setProtocol(res);
    } catch (err: any) {
      notify.error(`Fehler bei Abnahmeprotokoll-Generierung: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleCopy = () => {
    if (!protocol) return;
    navigator.clipboard.writeText(protocol.markdown_content);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <Dialog
      header={
        <div className="flex align-items-center gap-2">
          <i className="pi pi-check-square text-purple-600" />
          <span>Formelles Abnahmeprotokoll (Sign-Off)</span>
        </div>
      }
      visible={visible}
      style={{ width: '750px', maxWidth: '95vw' }}
      modal
      onHide={onHide}
      footer={
        <div className="flex justify-content-between align-items-center">
          <span className="text-xs text-500">
            Revisionssicher abgelegt unter <code>docs/acceptance-protocols/</code>
          </span>
          <div className="flex gap-2">
            {protocol && (
              <Button
                label={copied ? "Kopiert!" : "Markdown kopieren"}
                icon={copied ? "pi pi-check" : "pi pi-copy"}
                className="p-button-outlined p-button-secondary p-button-sm"
                onClick={handleCopy}
              />
            )}
            <Button
              label={protocol ? "Neu generieren" : "Abnahmeprotokoll erstellen"}
              icon="pi pi-file-edit"
              loading={loading}
              onClick={handleGenerate}
            />
          </div>
        </div>
      }
    >
      <div className="flex flex-column gap-3 py-2">
        <div className="p-3 border-round surface-50 border-1 surface-border flex justify-content-between align-items-center">
          <div>
            <span className="text-xs text-500 block uppercase font-bold tracking-wider">Gegenstand der Abnahme</span>
            <span className="font-semibold text-900 text-sm">🧵 {threadTitle}</span>
          </div>
          <div>
            <span className="text-xs text-500 block uppercase font-bold tracking-wider">Prüfer / Tester</span>
            <span className="font-semibold text-900 text-sm">👤 {testerName}</span>
          </div>
        </div>

        {!protocol ? (
          <div className="text-center py-5 text-500">
            <i className="pi pi-file-check text-4xl mb-3 block text-purple-600" />
            <p className="m-0 text-sm">
              Klicke auf <strong>"Abnahmeprotokoll erstellen"</strong>, um alle Testfälle, Story Points,
              Architekturfreigaben und den Erledigungsstatus formell zu signieren.
            </p>
          </div>
        ) : (
          <div>
            <div className="flex justify-content-between align-items-center mb-2">
              <span className="text-xs font-mono text-500">Protokoll-ID: {protocol.protocol_id}</span>
              <Tag
                value={protocol.status === 'APPROVED' ? 'Vollständig Abgenommen' : 'Vorbehaltlich / Offen'}
                severity={protocol.status === 'APPROVED' ? 'success' : 'warning'}
              />
            </div>

            <div className="p-3 border-round bg-white border-1 surface-border">
              <MarkdownViewer content={protocol.markdown_content} maxHeight="24rem" />
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
};
