import React, { useState, useEffect } from 'react';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Checkbox } from 'primereact/checkbox';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { CollaborationWidget } from '../types';

interface CollaborationWidgetsSectionProps {
  threadId?: string;
  taskId?: string;
}

export const CollaborationWidgetsSection: React.FC<CollaborationWidgetsSectionProps> = ({
  threadId,
  taskId,
}) => {
  const [widgets, setWidgets] = useState<CollaborationWidget[]>([]);
  const [loading, setLoading] = useState(false);
  const [createDialogOpen, setCreateDialogOpen] = useState(false);

  // New widget form
  const [newTitle, setNewTitle] = useState('');
  const [newType, setNewType] = useState<'CHECKLIST' | 'DECISION_TREE' | 'MERMAID_FLOW' | 'ARCHITECTURE_NOTE'>('CHECKLIST');
  const [newItemText, setNewItemText] = useState('');
  const [titleError, setTitleError] = useState('');
  const [saving, setSaving] = useState(false);
  const notify = useNotify();

  const loadWidgets = async () => {
    setLoading(true);
    try {
      const data = await api.getWidgets({ thread_id: threadId, task_id: taskId });
      setWidgets(data);
    } catch (err: any) {
      notify.error(`Widgets konnten nicht geladen werden: ${err?.message || 'unbekannter Fehler'}`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadWidgets();
  }, [threadId, taskId]);

  const handleToggleChecklist = async (widget: CollaborationWidget, itemIndex: number) => {
    const updatedItems = [...(widget.content_data.items || [])];
    if (updatedItems[itemIndex]) {
      updatedItems[itemIndex].completed = !updatedItems[itemIndex].completed;
      const updatedWidget = {
        ...widget,
        content_data: {
          ...widget.content_data,
          items: updatedItems,
        },
      };
      // Optimistic update
      setWidgets((prev) => prev.map((w) => (w.id === widget.id ? updatedWidget : w)));
      try {
        await api.updateWidget(widget.id, {
          title: widget.title,
          content_data: updatedWidget.content_data,
        });
      } catch (err: any) {
        notify.error(`Änderung nicht gespeichert: ${err?.message || 'unbekannter Fehler'}`);
        loadWidgets();
      }
    }
  };

  const handleVoteDecision = async (widget: CollaborationWidget, optionIndex: number) => {
    const updatedOptions = [...(widget.content_data.options || [])];
    if (updatedOptions[optionIndex]) {
      updatedOptions[optionIndex].votes = (updatedOptions[optionIndex].votes || 0) + 1;
      const updatedWidget = {
        ...widget,
        content_data: {
          ...widget.content_data,
          options: updatedOptions,
        },
      };
      setWidgets((prev) => prev.map((w) => (w.id === widget.id ? updatedWidget : w)));
      try {
        await api.updateWidget(widget.id, {
          title: widget.title,
          content_data: updatedWidget.content_data,
        });
      } catch (err: any) {
        notify.error(`Stimme nicht gespeichert: ${err?.message || 'unbekannter Fehler'}`);
        loadWidgets();
      }
    }
  };

  const handleCreateWidget = async () => {
    if (!newTitle.trim()) {
      // Nicht still abbrechen (TW-65): sagen, was fehlt
      setTitleError('Bitte einen Titel eingeben. Ohne Titel wird das Widget nicht gespeichert.');
      return;
    }
    setTitleError('');

    let initialContentData: Record<string, any> = {};
    if (newType === 'CHECKLIST') {
      const items = newItemText
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
        .map((label, idx) => ({ id: `chk-${idx}`, label, completed: false }));
      initialContentData = { items: items.length > 0 ? items : [{ id: '1', label: 'Initialer Prüfschritt', completed: false }] };
    } else if (newType === 'DECISION_TREE') {
      const options = newItemText
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
        .map((title) => ({ title, votes: 0, pros: 'Vorteilhaft', cons: 'Aufwand' }));
      initialContentData = {
        question: newTitle,
        options: options.length > 0 ? options : [
          { title: 'Option A (Standard REST)', votes: 1, pros: 'Schnell umsetzbar', cons: 'Keine Push-Updates' },
          { title: 'Option B (Event-Driven / Webhook)', votes: 2, pros: 'Echtzeitfähig', cons: 'Höherer Setup-Aufwand' },
        ],
      };
    } else if (newType === 'MERMAID_FLOW') {
      initialContentData = {
        mermaid_code: newItemText.trim() || 'graph TD;\n  A[Frontend] -->|HTTP POST| B(Django Ninja API);\n  B --> C[(SQLite/Postgres)];',
      };
    } else {
      initialContentData = {
        note: newItemText.trim() || 'Wichtige Architektur-Entscheidung (ADR)',
        author: 'Lead Architect',
      };
    }

    setSaving(true);
    try {
      const created = await api.createWidget({
        thread_id: threadId || null,
        task_id: taskId || null,
        widget_type: newType,
        title: newTitle.trim(),
        content_data: initialContentData,
      });
      setCreateDialogOpen(false);
      setNewTitle('');
      setNewItemText('');
      notify.success(`Widget „${created?.title || newTitle.trim()}“ wurde angelegt.`);
      await loadWidgets();
    } catch (err: any) {
      // Der Dialog bleibt mit allen Eingaben offen
      notify.error(`Widget nicht gespeichert: ${err?.message || 'unbekannter Fehler'}`);
    } finally {
      setSaving(false);
    }
  };

  const getWidgetTypeBadge = (type: string) => {
    switch (type) {
      case 'CHECKLIST':
        return <Tag value="Checkliste" icon="pi pi-check-square" severity="success" />;
      case 'DECISION_TREE':
        return <Tag value="Entscheidungsbaum" icon="pi pi-sitemap" severity="warning" />;
      case 'MERMAID_FLOW':
        return <Tag value="Mermaid Ablauf" icon="pi pi-chart-line" severity="info" />;
      case 'ARCHITECTURE_NOTE':
        return <Tag value="Architektur-Notiz" icon="pi pi-bookmark" severity="danger" />;
      default:
        return <Tag value={type} />;
    }
  };

  // Ein einziger Dialog an fester Stelle: Wechselt die Ansicht zwischen „leer“ und „Liste“ (z. B. während des Ladens),
  // bleibt er mit allen Eingaben offen (TW-65).
  const createDialog = (
    <Dialog
      header="Neues Kollaborations-Widget erstellen"
      visible={createDialogOpen}
      style={{ width: '480px', maxWidth: '95vw' }}
      onHide={() => setCreateDialogOpen(false)}
      footer={
        <div className="flex justify-content-end gap-2">
          <Button label="Abbrechen" text onClick={() => setCreateDialogOpen(false)} />
          <Button label="Widget speichern" icon="pi pi-check" loading={saving} onClick={handleCreateWidget} />
        </div>
      }
    >
      <div className="flex flex-column gap-3 mt-2 text-sm">
        <div>
          <label className="block font-semibold mb-1 text-xs">Titel des Widgets *</label>
          <InputText
            value={newTitle}
            onChange={(e) => {
              setNewTitle(e.target.value);
              if (titleError && e.target.value.trim()) setTitleError('');
            }}
            placeholder="z.B. Architektur-Checkliste oder API-Entscheidung"
            className={`w-full${titleError ? ' p-invalid' : ''}`}
            aria-label="Titel des Widgets"
            aria-invalid={Boolean(titleError)}
          />
          {titleError && (
            <small className="p-error block mt-1" role="alert">
              {titleError}
            </small>
          )}
        </div>
        <div>
          <label className="block font-semibold mb-1 text-xs">Widget-Typ</label>
          <Dropdown
            value={newType}
            options={[
              { label: 'Interaktive Checkliste', value: 'CHECKLIST' },
              { label: 'Entscheidungsbaum (Voting)', value: 'DECISION_TREE' },
              { label: 'Mermaid Ablaufdiagramm', value: 'MERMAID_FLOW' },
              { label: 'Architektur-Notiz', value: 'ARCHITECTURE_NOTE' },
            ]}
            onChange={(e) => setNewType(e.value)}
            className="w-full"
          />
        </div>
        <div>
          <label className="block font-semibold mb-1 text-xs">
            {newType === 'CHECKLIST'
              ? 'Punkte (einer pro Zeile)'
              : newType === 'DECISION_TREE'
              ? 'Optionen (eine pro Zeile)'
              : 'Inhalt / Mermaid Code'}
          </label>
          <InputTextarea
            value={newItemText}
            onChange={(e) => setNewItemText(e.target.value)}
            rows={4}
            className="w-full text-xs"
            placeholder={
              newType === 'CHECKLIST'
                ? 'JWT Signatur prüfen\nRate-Limit konfigurieren\nAudit-Log testen'
                : newType === 'DECISION_TREE'
                ? 'PostgreSQL\nSQLite\nMongoDB'
                : 'graph TD; A-->B;'
            }
          />
        </div>
      </div>
    </Dialog>
  );

  const isEmpty = !loading && widgets.length === 0;


  return (
    <>
      {isEmpty ? (
        <div className="mt-2 flex align-items-center justify-content-end">
          <Button
            label="Widget hinzufügen"
            icon="pi pi-plus"
            size="small"
            text
            severity="secondary"
            onClick={() => setCreateDialogOpen(true)}
          />
        </div>
      ) : (
      <div className="surface-card border-round p-3 shadow-1 my-3 border-left-3 border-purple-500">
        <div className="flex align-items-center justify-content-between mb-3">
          <div className="flex align-items-center gap-2">
            <i className="pi pi-box text-purple-600 text-lg"></i>
            <h4 className="m-0 font-semibold text-900 text-sm">
              Kollaborations-Widgets & Living Docs ({widgets.length})
            </h4>
          </div>
          <Button
            label="Widget hinzufügen"
            icon="pi pi-plus"
            size="small"
            outlined
            className="p-button-teal"
            onClick={() => setCreateDialogOpen(true)}
          />
        </div>

        {loading && widgets.length === 0 ? (
          <div className="text-xs text-500 py-2">Lade Widgets...</div>
        ) : widgets.length === 0 ? (
          <div className="text-xs text-500 italic py-1">
            Noch keine interaktiven Kollaborations-Widgets für diesen Bereich vorhanden. Erstellen Sie eine Checkliste, einen Entscheidungsbaum oder ein Ablaufdiagramm.
          </div>
        ) : (
          <div className="grid">
            {widgets.map((w) => (
              <div key={w.id} className="col-12 md:col-6">
                <Card
                  className="h-full surface-50 border-1 surface-border shadow-none"
                  title={
                    <div className="flex align-items-center justify-content-between text-sm font-bold text-900">
                      <span>{w.title}</span>
                      {getWidgetTypeBadge(w.widget_type)}
                    </div>
                  }
                >
                  {/* CHECKLIST */}
                  {w.widget_type === 'CHECKLIST' && (
                    <div className="flex flex-column gap-2 text-xs">
                      {(w.content_data.items || []).map((item: any, idx: number) => (
                        <div key={item.id || idx} className="flex align-items-center gap-2">
                          <Checkbox
                            inputId={`chk-${w.id}-${idx}`}
                            checked={!!item.completed}
                            onChange={() => handleToggleChecklist(w, idx)}
                          />
                          <label
                            htmlFor={`chk-${w.id}-${idx}`}
                            className={`cursor-pointer ${
                              item.completed ? 'line-through text-400' : 'text-800'
                            }`}
                          >
                            {item.label}
                          </label>
                        </div>
                      ))}
                    </div>
                  )}

                  {/* DECISION TREE */}
                  {w.widget_type === 'DECISION_TREE' && (
                    <div className="flex flex-column gap-2 text-xs">
                      {w.content_data.question && (
                        <p className="font-semibold text-700 m-0 mb-1">{w.content_data.question}</p>
                      )}
                      {(w.content_data.options || []).map((opt: any, idx: number) => (
                        <div
                          key={idx}
                          className="p-2 border-round surface-card border-1 surface-border flex align-items-center justify-content-between"
                        >
                          <div>
                            <div className="font-bold text-800">{opt.title}</div>
                            {opt.pros && <span className="text-green-600 block">✓ {opt.pros}</span>}
                            {opt.cons && <span className="text-orange-600 block">⚠ {opt.cons}</span>}
                          </div>
                          <Button
                            icon="pi pi-thumbs-up"
                            label={`${opt.votes || 0}`}
                            size="small"
                            outlined
                            className="p-button-sm ml-2"
                            onClick={() => handleVoteDecision(w, idx)}
                          />
                        </div>
                      ))}
                    </div>
                  )}

                  {/* MERMAID FLOW */}
                  {w.widget_type === 'MERMAID_FLOW' && (
                    <div className="text-xs">
                      <pre className="p-2 border-round bg-gray-900 text-purple-300 font-mono text-xs overflow-x-auto m-0">
                        {w.content_data.mermaid_code || 'graph LR;\n  A --> B;'}
                      </pre>
                    </div>
                  )}

                  {/* ARCHITECTURE NOTE */}
                  {w.widget_type === 'ARCHITECTURE_NOTE' && (
                    <div className="text-xs surface-card p-2 border-round border-1 surface-border">
                      <p className="m-0 text-700 whitespace-pre-line">{w.content_data.note}</p>
                      {w.content_data.author && (
                        <div className="text-right text-400 mt-2 italic">— {w.content_data.author}</div>
                      )}
                    </div>
                  )}
                </Card>
              </div>
            ))}
          </div>
        )}

      </div>
      )}
      {createDialog}
    </>
  );
};
