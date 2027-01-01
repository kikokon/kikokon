import React, { useCallback, useImperativeHandle, useRef } from 'react';
import { Excalidraw, MainMenu } from '@excalidraw/excalidraw';
import '@excalidraw/excalidraw/index.css';
import { useTheme } from '../context/ThemeContext';
import type { ExcalidrawImperativeAPI, ExcalidrawInitialDataState } from '@excalidraw/excalidraw/types';
import {
  buildScene,
  mapLinks,
  sceneFingerprint,
  selectionItems,
  taskPathFromLink,
  withLinks,
  type BoardElement,
  type SelectionItem,
  type WhiteboardScene,
} from '../utils/whiteboard';
import { openAppWindow, withBase, withoutBase } from '../utils/basePath';

export interface WhiteboardEditorHandle {
  /** Die Zeichnung, wie sie gespeichert wird */
  getScene: () => WhiteboardScene;
  getSelection: () => SelectionItem[];
  setLinks: (links: Record<string, string>) => void;
  /** Der jetzige Stand gilt als gespeichert */
  markSaved: () => void;
}

interface WhiteboardEditorProps {
  scene: WhiteboardScene;
  onDirtyChange: (dirty: boolean) => void;
  ref?: React.Ref<WhiteboardEditorHandle>;
}

/**
 * Die Zeichenfläche (TW-108). Sie steckt in einem eigenen Bündel und wird erst geladen, wenn jemand
 * ein Whiteboard öffnet. Gespeichert wird nicht hier, sondern ausdrücklich über die Seite.
 */
const WhiteboardEditor: React.FC<WhiteboardEditorProps> = ({ scene, onDirtyChange, ref }) => {
  const { theme } = useTheme();
  const apiRef = useRef<ExcalidrawImperativeAPI | null>(null);
  const savedRef = useRef<string>(sceneFingerprint(scene.elements));
  const dirtyRef = useRef(false);
  // Die Fläche bekommt ihre Zeichnung nur beim Start; spätere Renderings dürfen sie nicht zurücksetzen.
  const initialRef = useRef<ExcalidrawInitialDataState>({
    elements: mapLinks(scene.elements, withBase),
    appState: scene.appState,
    files: scene.files,
    scrollToContent: !('scrollX' in scene.appState),
  } as unknown as ExcalidrawInitialDataState);

  const report = useCallback(
    (elements: readonly BoardElement[]) => {
      const dirty = sceneFingerprint(elements) !== savedRef.current;
      if (dirty !== dirtyRef.current) {
        dirtyRef.current = dirty;
        onDirtyChange(dirty);
      }
    },
    [onDirtyChange],
  );

  const liveElements = () => (apiRef.current?.getSceneElementsIncludingDeleted() || []) as unknown as BoardElement[];

  useImperativeHandle(
    ref,
    () => ({
      getScene: () =>
        buildScene(
          mapLinks(liveElements(), withoutBase),
          (apiRef.current?.getAppState() || {}) as unknown as Record<string, unknown>,
          (apiRef.current?.getFiles() || {}) as unknown as Record<string, unknown>,
        ),
      getSelection: () => selectionItems(liveElements(), apiRef.current?.getAppState().selectedElementIds || {}),
      setLinks: (links) => {
        const api = apiRef.current;
        if (!api) return;
        api.updateScene({ elements: mapLinks(withLinks(liveElements(), links), withBase) as never });
        report(liveElements());
      },
      markSaved: () => {
        savedRef.current = sceneFingerprint(liveElements());
        report(liveElements());
      },
    }),
    [report],
  );

  return (
    <Excalidraw
      excalidrawAPI={(api) => {
        apiRef.current = api;
      }}
      initialData={initialRef.current}
      langCode="de-DE"
      theme={theme}
      aiEnabled={false}
      isCollaborating={false}
      validateEmbeddable={false}
      UIOptions={{ canvasActions: { saveToActiveFile: false, toggleTheme: false } }}
      onChange={(elements) => report(elements as unknown as BoardElement[])}
      onLinkOpen={(element, event) => {
        // Verknüpfte Tasks in einem neuen Tab öffnen – sonst wäre die ungespeicherte Zeichnung weg
        const link = element.link || '';
        const taskPath = taskPathFromLink(link);
        if (taskPath || withBase(link) !== link) {
          event.preventDefault();
          // Auch eine vollständige Adresse ohne Unterpfad, z. B. aus der Zeit vor einem Umzug
          openAppWindow(taskPath || link, '_blank', 'noopener');
        }
      }}
    >
      <MainMenu>
        <MainMenu.DefaultItems.LoadScene />
        <MainMenu.DefaultItems.Export />
        <MainMenu.DefaultItems.SaveAsImage />
        <MainMenu.DefaultItems.SearchMenu />
        <MainMenu.DefaultItems.Help />
        <MainMenu.DefaultItems.ClearCanvas />
        <MainMenu.Separator />
        <MainMenu.DefaultItems.ChangeCanvasBackground />
      </MainMenu>
    </Excalidraw>
  );
};

export default WhiteboardEditor;
