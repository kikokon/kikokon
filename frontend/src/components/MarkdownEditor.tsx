import React, { useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { InputTextarea } from 'primereact/inputtextarea';
import { MarkdownViewer } from './MarkdownViewer';
import { MicButton } from './MicButton';

type EditorMode = 'edit' | 'split' | 'preview';

interface MarkdownEditorProps {
  id?: string;
  value: string;
  onChange: (nextValue: string) => void;
  placeholder?: string;
  rows?: number;
  minHeight?: string;
  defaultMode?: EditorMode;
  resetKey?: string | number;
}

/**
 * Lightweight Markdown editor with formatting toolbar, live split preview,
 * and full preview mode powered by the existing MarkdownViewer.
 */
export const MarkdownEditor: React.FC<MarkdownEditorProps> = ({
  id,
  value,
  onChange,
  placeholder,
  rows = 12,
  minHeight = '16rem',
  defaultMode = 'edit',
  resetKey,
}) => {
  const [mode, setMode] = useState<EditorMode>(defaultMode);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const [past, setPast] = useState<string[]>([]);
  const [future, setFuture] = useState<string[]>([]);
  const lastEditAtRef = useRef<number>(0);
  const lastInternalValueRef = useRef<string>(value);
  const lastResetKeyRef = useRef<string | number | undefined>(resetKey);

  useEffect(() => {
    if (resetKey !== lastResetKeyRef.current) {
      lastResetKeyRef.current = resetKey;
      lastInternalValueRef.current = value;
      setPast([]);
      setFuture([]);
      setMode(defaultMode);
      lastEditAtRef.current = 0;
      return;
    }
    // External value updates within the same item (e.g. adopting AI text, inserting image) remain undoable
    if (value !== lastInternalValueRef.current) {
      const prevValue = lastInternalValueRef.current;
      lastInternalValueRef.current = value;
      setPast((prev) => [...prev.slice(-99), prevValue]);
      setFuture([]);
      lastEditAtRef.current = 0;
    }
  }, [value, resetKey]);

  const commitChange = (nextValue: string, immediate = false) => {
    if (nextValue === value) return;
    const now = Date.now();
    const shouldPushSnapshot = immediate || now - lastEditAtRef.current > 400 || past.length === 0;
    if (shouldPushSnapshot) {
      setPast((prev) => [...prev.slice(-99), value]);
    }
    setFuture([]);
    lastEditAtRef.current = immediate ? 0 : now;
    lastInternalValueRef.current = nextValue;
    onChange(nextValue);
  };

  const handleUndo = () => {
    if (past.length === 0) return;
    const previous = past[past.length - 1];
    setPast((prev) => prev.slice(0, -1));
    setFuture((prev) => [...prev, value]);
    lastEditAtRef.current = 0;
    lastInternalValueRef.current = previous;
    onChange(previous);
    requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const handleRedo = () => {
    if (future.length === 0) return;
    const next = future[future.length - 1];
    setFuture((prev) => prev.slice(0, -1));
    setPast((prev) => [...prev.slice(-99), value]);
    lastEditAtRef.current = 0;
    lastInternalValueRef.current = next;
    onChange(next);
    requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const applyWrap = (prefix: string, suffix: string, fallbackText: string) => {
    const el = textareaRef.current;
    if (!el) {
      commitChange(`${value}${prefix}${fallbackText}${suffix}`, true);
      return;
    }
    const start = el.selectionStart ?? value.length;
    const end = el.selectionEnd ?? value.length;
    const selected = value.slice(start, end) || fallbackText;
    const next = `${value.slice(0, start)}${prefix}${selected}${suffix}${value.slice(end)}`;
    commitChange(next, true);

    requestAnimationFrame(() => {
      el.focus();
      const cursorStart = start + prefix.length;
      el.setSelectionRange(cursorStart, cursorStart + selected.length);
    });
  };

  const applyLinePrefix = (prefix: string, fallbackText: string) => {
    const el = textareaRef.current;
    if (!el) {
      const sep = value && !value.endsWith('\n') ? '\n' : '';
      commitChange(`${value}${sep}${prefix}${fallbackText}`, true);
      return;
    }
    const start = el.selectionStart ?? value.length;
    const end = el.selectionEnd ?? value.length;
    const selected = value.slice(start, end);

    if (selected) {
      const prefixed = selected
        .split('\n')
        .map((line) => `${prefix}${line}`)
        .join('\n');
      const next = `${value.slice(0, start)}${prefixed}${value.slice(end)}`;
      commitChange(next, true);
      requestAnimationFrame(() => {
        el.focus();
        el.setSelectionRange(start, start + prefixed.length);
      });
      return;
    }

    const lineStart = value.lastIndexOf('\n', Math.max(0, start - 1)) + 1;
    const before = value.slice(0, lineStart);
    const after = value.slice(lineStart);
    const insertion = after.length === 0 || after.startsWith('\n') ? `${prefix}${fallbackText}` : prefix;
    const next = `${before}${insertion}${after}`;
    commitChange(next, true);
    requestAnimationFrame(() => {
      el.focus();
      const pos = lineStart + insertion.length;
      el.setSelectionRange(pos, pos);
    });
  };

  const insertBlock = (snippet: string) => {
    const el = textareaRef.current;
    const start = el?.selectionStart ?? value.length;
    const end = el?.selectionEnd ?? value.length;
    const leadingNewline = start > 0 && value[start - 1] !== '\n' ? '\n' : '';
    const trailingNewline = end < value.length && value[end] !== '\n' ? '\n' : '';
    const insertion = `${leadingNewline}${snippet}${trailingNewline}`;
    const next = `${value.slice(0, start)}${insertion}${value.slice(end)}`;
    commitChange(next, true);
    requestAnimationFrame(() => {
      if (el) {
        el.focus();
        const pos = start + insertion.length;
        el.setSelectionRange(pos, pos);
      }
    });
  };

  const showEditor = mode === 'edit' || mode === 'split';
  const showPreview = mode === 'preview' || mode === 'split';
  const compactButtonStyle: React.CSSProperties = { width: 'auto', flex: '0 0 auto' };

  return (
    <div className="border-1 surface-border border-round overflow-hidden bg-white">
      {/* Toolbar */}
      <div className="flex flex-wrap align-items-center justify-content-between gap-2 px-2 py-1 bg-gray-50 border-bottom-1 surface-border">
        <div className="flex flex-wrap align-items-center gap-1">
          {showEditor && (
            <>
              <Button
                type="button"
                label="B"
                size="small"
                text
                severity="secondary"
                className="font-bold px-2 py-1 text-xs"
                style={compactButtonStyle}
                tooltip="Fett (**Text**)"
                onClick={() => applyWrap('**', '**', 'fetter Text')}
              />
              <Button
                type="button"
                label="I"
                size="small"
                text
                severity="secondary"
                className="font-italic px-2 py-1 text-xs"
                style={compactButtonStyle}
                tooltip="Kursiv (*Text*)"
                onClick={() => applyWrap('*', '*', 'kursiver Text')}
              />
              <Button
                type="button"
                label="H2"
                size="small"
                text
                severity="secondary"
                className="font-semibold px-2 py-1 text-xs"
                style={compactButtonStyle}
                tooltip="Überschrift (## )"
                onClick={() => applyLinePrefix('## ', 'Überschrift')}
              />
              <Button
                type="button"
                icon="pi pi-list"
                size="small"
                text
                severity="secondary"
                className="px-2 py-1 text-xs"
                style={compactButtonStyle}
                aria-label="Aufzählung (- )"
                tooltip="Aufzählung (- )"
                onClick={() => applyLinePrefix('- ', 'Listenpunkt')}
              />
              <Button
                type="button"
                icon="pi pi-check-square"
                size="small"
                text
                severity="secondary"
                className="px-2 py-1 text-xs"
                style={compactButtonStyle}
                aria-label="Checkliste / Akzeptanzkriterium (- [ ] )"
                tooltip="Checkliste / Akzeptanzkriterium (- [ ] )"
                onClick={() => applyLinePrefix('- [ ] ', 'Akzeptanzkriterium')}
              />
              <Button
                type="button"
                icon="pi pi-code"
                size="small"
                text
                severity="secondary"
                className="px-2 py-1 text-xs"
                style={compactButtonStyle}
                aria-label="Inline-Code (`code`)"
                tooltip="Inline-Code (`code`)"
                onClick={() => applyWrap('`', '`', 'code')}
              />
              <Button
                type="button"
                label="{ }"
                size="small"
                text
                severity="secondary"
                className="font-mono px-2 py-1 text-xs"
                style={compactButtonStyle}
                tooltip="Codeblock (```)"
                onClick={() => insertBlock('```\n\n```')}
              />
              <Button
                type="button"
                icon="pi pi-link"
                size="small"
                text
                severity="secondary"
                className="px-2 py-1 text-xs"
                style={compactButtonStyle}
                aria-label="Link ([Titel](https://...))"
                tooltip="Link ([Titel](https://...))"
                onClick={() => applyWrap('[', '](https://)', 'Link-Text')}
              />
              <span className="border-left-1 surface-border h-1rem mx-1" />
              <Button
                type="button"
                icon="pi pi-undo"
                size="small"
                text
                severity="secondary"
                className="px-2 py-1 text-xs"
                style={compactButtonStyle}
                disabled={past.length === 0}
                aria-label="Rückgängig (Strg+Z)"
                tooltip="Rückgängig (Strg+Z)"
                onClick={handleUndo}
              />
              <Button
                type="button"
                icon="pi pi-refresh"
                size="small"
                text
                severity="secondary"
                className="px-2 py-1 text-xs"
                style={compactButtonStyle}
                disabled={future.length === 0}
                aria-label="Wiederholen (Strg+Y)"
                tooltip="Wiederholen (Strg+Y)"
                onClick={handleRedo}
              />
            </>
          )}
        </div>

        <div className="flex align-items-center gap-1 flex-shrink-0">
          <MicButton value={value} onChange={onChange} />
          <Button
            type="button"
            label="Editor"
            icon="pi pi-pencil"
            size="small"
            text={mode !== 'edit'}
            severity={mode === 'edit' ? 'info' : 'secondary'}
            className="px-2 py-1 text-xs"
            style={compactButtonStyle}
            onClick={() => setMode('edit')}
          />
          <Button
            type="button"
            label="Geteilt"
            icon="pi pi-th-large"
            size="small"
            text={mode !== 'split'}
            severity={mode === 'split' ? 'info' : 'secondary'}
            className="px-2 py-1 text-xs hidden md:inline-flex"
            style={compactButtonStyle}
            onClick={() => setMode('split')}
          />
          <Button
            type="button"
            label="Vorschau"
            icon="pi pi-eye"
            size="small"
            text={mode !== 'preview'}
            severity={mode === 'preview' ? 'info' : 'secondary'}
            className="px-2 py-1 text-xs"
            style={compactButtonStyle}
            onClick={() => setMode('preview')}
          />
        </div>
      </div>

      {/* Editor & Preview Panes */}
      <div className={mode === 'split' ? 'grid grid-nogutter' : ''}>
        {showEditor && (
          <div className={mode === 'split' ? 'col-12 md:col-6 border-right-1 surface-border' : ''}>
            <InputTextarea
              ref={textareaRef}
              id={id}
              value={value}
              onChange={(e) => commitChange(e.target.value)}
              onKeyDown={(e) => {
                if ((e.ctrlKey || e.metaKey) && !e.altKey) {
                  const key = e.key.toLowerCase();
                  if (key === 'z' && !e.shiftKey) {
                    e.preventDefault();
                    handleUndo();
                  } else if (key === 'y' || (key === 'z' && e.shiftKey)) {
                    e.preventDefault();
                    handleRedo();
                  }
                }
              }}
              rows={rows}
              autoResize
              placeholder={placeholder}
              className="w-full border-none border-noround text-sm font-mono shadow-none"
              style={{ minHeight }}
            />
          </div>
        )}
        {showPreview && (
          <div
            className={`p-3 bg-white overflow-y-auto ${mode === 'split' ? 'col-12 md:col-6' : ''}`}
            style={{ minHeight }}
          >
            {value.trim() ? (
              <MarkdownViewer content={value} />
            ) : (
              <span className="text-xs text-400 italic">
                Keine Beschreibung vorhanden. Im Editor Markdown eingeben, um die Vorschau zu sehen.
              </span>
            )}
          </div>
        )}
      </div>
    </div>
  );
};
