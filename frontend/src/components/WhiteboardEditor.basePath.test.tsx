import { createRef } from 'react';
import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { setBasePath } from '../utils/basePath.testutil';
import type { BoardElement } from '../utils/whiteboard';

// Die echte Zeichenfläche braucht ein Canvas; der Stellvertreter merkt sich nur die Elemente.
const board = vi.hoisted(() => ({ elements: [] as Record<string, unknown>[], props: {} as Record<string, any> }));
vi.mock('@excalidraw/excalidraw/index.css', () => ({}));
vi.mock('../context/ThemeContext', () => ({ useTheme: () => ({ theme: 'light' }) }));
vi.mock('@excalidraw/excalidraw', async () => {
  const { useEffect } = await import('react');
  const Nothing = () => null;
  return {
    MainMenu: Object.assign(Nothing, { Separator: Nothing, DefaultItems: new Proxy({}, { get: () => Nothing }) }),
    Excalidraw: (props: Record<string, any>) => {
      board.props = props;
      useEffect(() => {
        board.elements = props.initialData.elements;
        props.excalidrawAPI({
          getSceneElementsIncludingDeleted: () => board.elements,
          getAppState: () => ({ selectedElementIds: {} }),
          getFiles: () => ({}),
          updateScene: ({ elements }: { elements: Record<string, unknown>[] }) => { board.elements = elements; },
        });
      }, []);
      return null;
    },
  };
});

import WhiteboardEditor, { type WhiteboardEditorHandle } from './WhiteboardEditor';

const BASE = '/org.example.kikokon-t';
const element = (id: string, link: string | null): BoardElement => ({ id, type: 'rectangle', version: 1, link });

beforeEach(() => setBasePath(BASE));
afterEach(() => {
  setBasePath('');
  vi.restoreAllMocks();
});

it('zeigt Verknüpfungen mit Unterpfad und speichert sie ohne ihn (TW-846)', () => {
  const elements = [element('a', '/tasks?task=1'), element('b', null), element('c', 'https://example.org/')];
  const ref = createRef<WhiteboardEditorHandle>();
  const onDirtyChange = vi.fn();
  render(<WhiteboardEditor scene={{ elements, appState: {}, files: {} }} onDirtyChange={onDirtyChange} ref={ref} />);
  const links = () => board.elements.map((el) => el.link);
  expect(links()).toEqual([`${BASE}/tasks?task=1`, null, 'https://example.org/']);

  act(() => board.props.onChange(board.elements));
  expect(onDirtyChange).not.toHaveBeenCalled();

  act(() => ref.current?.setLinks({ b: '/tasks?task=2' }));
  expect(links()[1]).toBe(`${BASE}/tasks?task=2`);
  expect(onDirtyChange).toHaveBeenLastCalledWith(true);

  const saved = ref.current?.getScene();
  expect(saved?.elements.map((el) => el.link)).toEqual(['/tasks?task=1', '/tasks?task=2', 'https://example.org/']);
  expect(JSON.stringify(saved)).not.toContain(BASE);
});

it('öffnet Verknüpfungen im Unterpfad', () => {
  const open = vi.spyOn(window, 'open').mockReturnValue(null);
  render(<WhiteboardEditor scene={{ elements: [], appState: {}, files: {} }} onDirtyChange={vi.fn()} />);
  const preventDefault = vi.fn();
  for (const link of ['/tasks?task=1', '/projects', `${window.location.origin}/tasks?task=2`]) board.props.onLinkOpen({ link }, { preventDefault });
  board.props.onLinkOpen({ link: 'https://example.org/' }, { preventDefault });
  expect(open.mock.calls.map(([url]) => url)).toEqual([`${BASE}/tasks?task=1`, `${BASE}/projects`, `${BASE}/tasks?task=2`]);
  expect(preventDefault).toHaveBeenCalledTimes(3);
});

it.each(['', BASE])('behält bei Task-Verknüpfungen Rücksprung und Anker (Unterpfad „%s“)', (base) => {
  setBasePath(base);
  const open = vi.spyOn(window, 'open').mockReturnValue(null);
  render(<WhiteboardEditor scene={{ elements: [], appState: {}, files: {} }} onDirtyChange={vi.fn()} />);
  const rest = 'returnTo=%2Fconcepts%3Fthread%3D3&returnLabel=TH-3#x';
  for (const link of [`/tasks?task=1&${rest}`, `/tasks?taskId=2&${rest}`, `/tasks?${rest.replace('#x', '')}&task=3`]) {
    for (const start of ['', window.location.origin]) {
      open.mockClear();
      board.props.onLinkOpen({ link: start + link }, { preventDefault: vi.fn() });
      expect(open.mock.calls[0]?.[0]).toBe(base + link);
    }
  }
});
