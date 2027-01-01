import React, { useEffect, useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { Button } from 'primereact/button';
import { InputTextarea } from 'primereact/inputtextarea';
import { InputSwitch } from 'primereact/inputswitch';
import { TabView, TabPanel } from 'primereact/tabview';
import { Tag } from 'primereact/tag';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { isPoOrAdminRole } from '../utils/permissions';
import { AttachmentPanel } from './AttachmentPanel';
import { MarkdownViewer } from './MarkdownViewer';
import { ProjectThread } from '../types';

interface ThreadDocsModalProps {
  visible: boolean;
  onHide: () => void;
  projectId: string;
  thread: ProjectThread | null;
  onDocsUpdated: () => void;
}

export const ThreadDocsModal: React.FC<ThreadDocsModalProps> = ({
  visible,
  onHide,
  projectId,
  thread,
  onDocsUpdated,
}) => {
  const notify = useNotify();
  const { currentUser } = useUser();
  const [publicHandbook, setPublicHandbook] = useState(false);
  const [savingHandbook, setSavingHandbook] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [activeTab, setActiveTab] = useState(0);
  const [copySuccess, setCopySuccess] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [editMode, setEditMode] = useState(false);
  const [savingEdits, setSavingEdits] = useState(false);
  const [docDraft, setDocDraft] = useState('');
  const [runbookDraft, setRunbookDraft] = useState('');
  const [trainingDraft, setTrainingDraft] = useState('');

  useEffect(() => {
    setPublicHandbook(Boolean(thread?.public_handbook));
  }, [thread?.id, thread?.public_handbook, visible]);

  useEffect(() => {
    if (thread) {
      setDocDraft(thread.documentation_markdown || '');
      setRunbookDraft(thread.runbook_markdown || '');
      setTrainingDraft(thread.training_markdown || '');
    }
  }, [thread?.id, thread?.documentation_markdown, thread?.runbook_markdown, thread?.training_markdown, visible]);

  if (!thread) return null;

  const isRunning = generating || thread.docs_generation_status === 'RUNNING';
  const effectiveError = errorText || (thread.docs_generation_status === 'FAILED' ? thread.docs_generation_error || 'Generierung fehlgeschlagen.' : null);

  const handleHandbookChange = async (enabled: boolean) => {
    setSavingHandbook(true);
    setErrorText(null);
    try {
      const saved = await api.updateThreadHandbook(projectId, thread.id, enabled);
      setPublicHandbook(saved.public_handbook);
      notify.success(saved.public_handbook ? 'Thread ins öffentliche Handbuch aufgenommen.' : 'Thread aus dem öffentlichen Handbuch genommen.');
      onDocsUpdated();
    } catch (err) {
      setErrorText(err instanceof Error ? err.message : 'Die Handbuchfreigabe konnte nicht gespeichert werden.');
    } finally {
      setSavingHandbook(false);
    }
  };

  const handleSaveEdits = async () => {
    setSavingEdits(true);
    setErrorText(null);
    try {
      await api.updateThread(projectId, thread.id, {
        title: thread.title,
        description: thread.description,
        objective: thread.objective,
        status: thread.status,
        phase: thread.phase,
        priority: thread.priority,
        tags: thread.tags || [],
        is_paused: Boolean(thread.is_paused),
        documentation_markdown: docDraft,
        runbook_markdown: runbookDraft,
        training_markdown: trainingDraft,
      });
      notify.success('Änderungen gespeichert.');
      setEditMode(false);
      onDocsUpdated();
    } catch (err: any) {
      setErrorText(err?.message || 'Änderungen konnten nicht gespeichert werden.');
    } finally {
      setSavingEdits(false);
    }
  };

  const appendImageMarkdownToActiveTab = (mdImage: string) => {
    const snippet = `\n\n${mdImage}\n`;
    if (activeTab === 0) setDocDraft((prev) => `${prev}${snippet}`);
    else if (activeTab === 1) setRunbookDraft((prev) => `${prev}${snippet}`);
    else setTrainingDraft((prev) => `${prev}${snippet}`);
  };

  const handleGenerate = async () => {
    setGenerating(true);
    setErrorText(null);
    try {
      const res = await api.generateThreadDocs(projectId, thread.id);
      if (res.status === 'RUNNING') {
        notify.info(res.message || 'Generierung läuft im Hintergrund – du kannst das Fenster schließen.');
      }
      onDocsUpdated();
    } catch (err: any) {
      setErrorText(err?.message || 'Dokumentation konnte nicht generiert werden.');
    } finally {
      setGenerating(false);
    }
  };

  const copyToClipboard = (text: string) => {
    navigator.clipboard.writeText(text);
    setCopySuccess(true);
    setTimeout(() => setCopySuccess(false), 2000);
  };

  const hasDocs = Boolean(thread.documentation_markdown || thread.runbook_markdown || thread.training_markdown);

  return (
    <Dialog
      header={
        <div className="flex align-items-center justify-content-between w-full pr-4">
          <div className="flex align-items-center gap-2">
            <i className="pi pi-book text-purple-600 text-xl"></i>
            <div>
              <span className="font-bold text-lg">Doku, Runbook &amp; Schulungsunterlagen</span>
              <span className="text-xs text-500 block">
                Thread: {thread.thread_key && <strong className="font-mono text-indigo-700 mr-1">{thread.thread_key}</strong>}<strong>{thread.title}</strong>
              </span>
            </div>
          </div>
          <div className="flex align-items-center gap-2">
            {thread.arch_approved_by && (
              <Tag value={`Architektur: ${thread.arch_approved_by} ✓`} severity="success" className="text-xs" />
            )}
            {thread.peer_reviewed_by && (
              <Tag value={`Review: ${thread.peer_reviewed_by}${thread.peer_review_same_person ? ' (dieselbe Person)' : ''} ✓`} severity="info" className="text-xs" />
            )}
          </div>
        </div>
      }
      visible={visible}
      style={{ width: '92vw', maxWidth: '1600px' }}
      maximizable
      modal
      onHide={() => {
        setErrorText(null);
        onHide();
      }}
      footer={
        <div className="flex justify-content-between align-items-center w-full">
          <Button
            label={isRunning ? 'KI generiert im Hintergrund...' : 'Doku, Runbook & Schulung mit KI generieren'}
            icon="pi pi-sparkles"
            className="p-button-outlined p-button-sm text-purple-700"
            loading={isRunning}
            disabled={isRunning}
            onClick={handleGenerate}
          />
          <div className="flex flex-wrap gap-2">
            {(hasDocs || editMode) && (
              <>
                <Button
                  type="button"
                  label={editMode ? 'Vorschau' : 'Bearbeiten'}
                  icon={editMode ? 'pi pi-eye' : 'pi pi-pencil'}
                  className="p-button-outlined p-button-sm"
                  onClick={() => setEditMode((prev) => !prev)}
                />
                {editMode && (
                  <Button
                    type="button"
                    label="Änderungen speichern"
                    icon="pi pi-save"
                    className="p-button-sm"
                    loading={savingEdits}
                    onClick={handleSaveEdits}
                  />
                )}
              </>
            )}
            {hasDocs && (
              <Button
                label={copySuccess ? 'Kopiert!' : 'Markdown kopieren'}
                icon={copySuccess ? 'pi pi-check' : 'pi pi-copy'}
                className="p-button-outlined p-button-sm p-button-secondary"
                onClick={() =>
                  copyToClipboard(
                    `# ${thread.title}\n\n## Dokumentation & ADR\n${thread.documentation_markdown || ''}\n\n## Betriebshandbuch\n${thread.runbook_markdown || ''}\n\n## Schulungsunterlagen & Anwenderleitfaden\n${thread.training_markdown || ''}`
                  )
                }
              />
            )}
            <Button label="Schließen" icon="pi pi-times" className="p-button-text p-button-sm" onClick={onHide} />
          </div>
        </div>
      }
    >
      {effectiveError && (
        <Message severity="error" text={effectiveError} className="w-full mb-3" />
      )}
      {isPoOrAdminRole(currentUser.role) && (
        <div className="flex align-items-center gap-2 mb-3">
          <InputSwitch
            inputId="thread-public-handbook"
            checked={publicHandbook}
            disabled={savingHandbook}
            onChange={(event) => handleHandbookChange(event.value)}
          />
          <div>
            <label htmlFor="thread-public-handbook">Im öffentlichen Handbuch</label>
            <small className="block text-500">Nur Threads mit Status COMPLETED werden exportiert.</small>
          </div>
        </div>
      )}
      {isRunning && (
        <Message
          severity="info"
          text="KI-Generierung läuft im Hintergrund – du kannst dieses Fenster jederzeit schließen. Sobald der Job fertig ist, aktualisiert sich die Übersicht automatisch."
          className="w-full mb-3"
        />
      )}
      {(!thread.arch_approved_by || !thread.peer_reviewed_by) && (
        <Message
          severity="info"
          text="Entwurfs-Modus: Architektur-Freigabe oder Peer-Review steht noch aus. Du kannst die Unterlagen bereits generieren; der Thread bleibt bis zur finalen Freigabe im aktuellen Status."
          className="w-full mb-3"
        />
      )}
      {!hasDocs && !editMode ? (
        <div className="text-center py-6 surface-50 border-round border-1 surface-border my-2">
          <i className="pi pi-file-edit text-4xl text-purple-600 mb-2 block"></i>
          <h3 className="m-0 text-base font-semibold text-800">Noch keine Unterlagen generiert</h3>
          <p className="text-xs text-500 max-w-28rem mx-auto mt-1 mb-3">
            Die KI fasst alle Aufgaben, Code-Snippets, Architektur-Freigaben und Diskussionen dieses Threads
            automatisch in <strong>Technischer Doku (ADR)</strong>, <strong>Betriebshandbuch</strong> und{' '}
            <strong>Schulungsunterlagen</strong> zusammen.
          </p>
          <div className="flex justify-content-center gap-2">
            <Button
              label={isRunning ? 'Läuft im Hintergrund...' : 'Jetzt Doku, Runbook & Schulung generieren'}
              icon="pi pi-sparkles"
              loading={isRunning}
              disabled={isRunning}
              onClick={handleGenerate}
              size="small"
            />
            <Button
              type="button"
              label="Manuell schreiben"
              icon="pi pi-pencil"
              outlined
              size="small"
              onClick={() => setEditMode(true)}
            />
          </div>
        </div>
      ) : (
        <div className="my-2 flex flex-column gap-3">
          <div className="text-xs text-500 bg-surface-50 p-2 border-round border-1 surface-border flex align-items-center justify-content-between">
            <span>
              <i className="pi pi-file mr-1 text-purple-600"></i>
              Versioniert im Git-Repository unter: <strong className="font-mono text-700">docs/runbooks/*.md</strong>
            </span>
            <span className="text-xxs">{editMode ? 'Bearbeitungs-Modus • Markdown & Bilder' : 'Automatisierte Dokumentation'}</span>
          </div>

          <TabView activeIndex={activeTab} onTabChange={(e) => setActiveTab(e.index)}>
            <TabPanel header="📐 Technische Dokumentation & ADR" leftIcon="pi pi-compass mr-2">
              {editMode ? (
                <InputTextarea
                  value={docDraft}
                  onChange={(e) => setDocDraft(e.target.value)}
                  rows={14}
                  className="w-full font-mono text-xs"
                  placeholder="Technische Dokumentation im Markdown-Format..."
                />
              ) : (
                <div className="surface-50 p-3 border-round border-1 surface-border">
                  <MarkdownViewer
                    content={thread.documentation_markdown || 'Keine Dokumentation hinterlegt.'}
                    maxHeight="26rem"
                  />
                </div>
              )}
            </TabPanel>
            <TabPanel header="🛠️ Betriebshandbuch & Runbook" leftIcon="pi pi-wrench mr-2">
              {editMode ? (
                <InputTextarea
                  value={runbookDraft}
                  onChange={(e) => setRunbookDraft(e.target.value)}
                  rows={14}
                  className="w-full font-mono text-xs"
                  placeholder="Betriebshandbuch / Runbook im Markdown-Format..."
                />
              ) : (
                <div className="surface-50 p-3 border-round border-1 surface-border">
                  <MarkdownViewer
                    content={thread.runbook_markdown || 'Kein Betriebshandbuch hinterlegt.'}
                    maxHeight="26rem"
                  />
                </div>
              )}
            </TabPanel>
            <TabPanel header="🎓 Schulungsunterlagen & Anwenderleitfaden" leftIcon="pi pi-book mr-2">
              {editMode ? (
                <InputTextarea
                  value={trainingDraft}
                  onChange={(e) => setTrainingDraft(e.target.value)}
                  rows={14}
                  className="w-full font-mono text-xs"
                  placeholder="Schulungsunterlagen & Anwenderleitfaden im Markdown-Format..."
                />
              ) : (
                <div className="surface-50 p-3 border-round border-1 surface-border">
                  <MarkdownViewer
                    content={thread.training_markdown || 'Noch keine Schulungsunterlagen generiert.'}
                    maxHeight="26rem"
                  />
                </div>
              )}
            </TabPanel>
          </TabView>

          <AttachmentPanel
            threadId={thread.id}
            readOnly={!editMode}
            listenGlobalPaste={visible && editMode}
            onInsertMarkdown={editMode ? appendImageMarkdownToActiveTab : undefined}
          />
        </div>
      )}
    </Dialog>
  );
};
