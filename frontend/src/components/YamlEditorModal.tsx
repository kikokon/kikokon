import React, { useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { Dropdown } from 'primereact/dropdown';
import { Button } from 'primereact/button';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { SnippetType } from '../types';

interface YamlEditorModalProps {
  visible: boolean;
  onHide: () => void;
  taskId: string;
  onSnippetSaved: () => void;
  initialSnippet?: {
    id?: string;
    title: string;
    snippet_type: SnippetType;
    code_content: string;
  };
}

export const YamlEditorModal: React.FC<YamlEditorModalProps> = ({
  visible,
  onHide,
  taskId,
  onSnippetSaved,
  initialSnippet,
}) => {
  const notify = useNotify();
  const [title, setTitle] = useState(initialSnippet?.title || '');
  const [snippetType, setSnippetType] = useState<SnippetType>(initialSnippet?.snippet_type || 'HA_AUTOMATION');
  const [code, setCode] = useState(initialSnippet?.code_content || '');

  const [validation, setValidation] = useState<{
    isValid: boolean | null;
    errors: string[];
    keys: string[];
  }>({ isValid: null, errors: [], keys: [] });

  const [isValidating, setIsValidating] = useState(false);
  const [isSaving, setIsSaving] = useState(false);

  const snippetTypeOptions = [
    { label: 'Home Assistant Automation', value: 'HA_AUTOMATION' },
    { label: 'Home Assistant Script', value: 'HA_SCRIPT' },
    { label: 'ESPHome Node Config', value: 'ESPHOME_YAML' },
    { label: 'MicroPython Script', value: 'MICROPYTHON' },
    { label: 'Node-RED Flow JSON', value: 'NODE_RED_FLOW' },
    { label: 'Generisches YAML', value: 'GENERIC_YAML' },
  ];

  const handleValidate = async () => {
    setIsValidating(true);
    try {
      const res = await api.validateYaml(code, snippetType);
      setValidation({
        isValid: res.is_valid,
        errors: res.errors,
        keys: res.parsed_keys,
      });
    } catch (err: any) {
      setValidation({
        isValid: false,
        errors: [err.message || 'Validierungsfehler'],
        keys: [],
      });
    } finally {
      setIsValidating(false);
    }
  };

  const handleSave = async () => {
    setIsSaving(true);
    try {
      await api.addSnippet(taskId, {
        title,
        snippet_type: snippetType,
        code_content: code,
      });
      onSnippetSaved();
      onHide();
    } catch (err: any) {
      notify.error(err.message || 'Fehler beim Speichern');
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <Dialog
      header="Code & YAML Snippet Editor"
      visible={visible}
      style={{ width: '92vw', maxWidth: '1600px' }}
      maximizable
      modal
      onHide={onHide}
      footer={
        <div className="flex justify-content-between align-items-center w-full">
          <div className="flex align-items-center gap-2">
            <Button
              label={isValidating ? 'Prüfe...' : 'YAML prüfen'}
              icon="pi pi-check-circle"
              className="p-button-outlined p-button-secondary"
              onClick={handleValidate}
              loading={isValidating}
            />
            {validation.isValid === true && (
              <Tag severity="success" value="YAML Valide & Konform" icon="pi pi-check" />
            )}
            {validation.isValid === false && (
              <Tag severity="danger" value="Fehler / Warnung" icon="pi pi-exclamation-triangle" />
            )}
          </div>
          <div className="flex gap-2">
            <Button label="Abbrechen" className="p-button-text" onClick={onHide} />
            <Button
              label="Snippet an Task binden"
              icon="pi pi-save"
              onClick={handleSave}
              loading={isSaving}
            />
          </div>
        </div>
      }
    >
      <div className="p-fluid flex flex-column gap-3 mt-2">
        <div className="grid">
          <div className="col-12 md:col-8 field">
            <label className="font-semibold text-sm">Snippet-Titel *</label>
            <InputText value={title} onChange={(e) => setTitle(e.target.value)} required />
          </div>
          <div className="col-12 md:col-4 field">
            <label className="font-semibold text-sm">Snippet-Typ</label>
            <Dropdown
              value={snippetType}
              options={snippetTypeOptions}
              onChange={(e) => setSnippetType(e.value)}
            />
          </div>
        </div>

        {/* Validation Errors Box */}
        {validation.errors.length > 0 && (
          <div className="flex flex-column gap-1">
            {validation.errors.map((err, i) => (
              <Message key={i} severity="warn" text={err} />
            ))}
          </div>
        )}

        {/* Code Area */}
        <div className="field">
          <div className="flex justify-content-between align-items-center mb-1">
            <label className="font-semibold text-sm">Code / Konfiguration</label>
            {validation.keys.length > 0 && (
              <span className="text-xs text-500">
                Gefundene Knoten: {validation.keys.join(', ')}
              </span>
            )}
          </div>
          <textarea
            value={code}
            onChange={(e) => setCode(e.target.value)}
            rows={14}
            className="w-full p-3 font-monospace text-sm surface-900 text-green-400 border-round border-none line-height-3"
            style={{ fontFamily: 'Consolas, monospace', resize: 'vertical' }}
            spellCheck={false}
          />
        </div>
      </div>
    </Dialog>
  );
};
