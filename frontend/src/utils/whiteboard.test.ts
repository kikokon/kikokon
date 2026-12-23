import { describe, expect, it } from 'vitest';
import { buildScene, formatBytes, sceneFingerprint, selectionItems, taskIdFromLink, taskLink, withLinks, type BoardElement } from './whiteboard';

const ELEMENTS: BoardElement[] = [
  { id: 'box', type: 'rectangle', boundElements: [{ id: 'arrow', type: 'arrow' }, { id: 'boxText', type: 'text' }], version: 3 },
  { id: 'boxText', type: 'text', containerId: 'box', text: 'Filter\n im  Board', version: 2 },
  { id: 'free', type: 'text', text: ' Export bauen ', link: '/tasks?task=t-9', version: 1 },
  { id: 'plain', type: 'ellipse', version: 1 },
  { id: 'gone', type: 'text', text: 'weg', isDeleted: true, version: 7 },
  { id: 'img', type: 'image', fileId: 'f1', version: 1 },
];

describe('whiteboard helpers', () => {
  it('builds and reads task links, also absolute ones of this page, and ignores foreign links', () => {
    expect(taskLink('abc 1')).toBe('/tasks?task=abc%201');
    expect(taskIdFromLink(taskLink('abc 1'))).toBe('abc 1');
    expect(taskIdFromLink(`${window.location.origin}/tasks?task=t-1&x=1`)).toBe('t-1');
    for (const link of ['', null, 'https://example.org/tasks?task=t-1', '/projects', 'javascript:alert(1)']) {
      expect(taskIdFromLink(link)).toBe('');
    }
  });

  it('counts a shape with its text once and keeps free text separate', () => {
    const items = selectionItems(ELEMENTS, { box: true, boxText: true, free: true, plain: true, gone: true });
    expect(items).toEqual([
      { id: 'box', text: 'Filter im Board', link: '' },
      { id: 'free', text: 'Export bauen', link: '/tasks?task=t-9' },
      { id: 'plain', text: '', link: '' },
    ]);
    expect(selectionItems(ELEMENTS, { boxText: true })).toEqual([{ id: 'box', text: 'Filter im Board', link: '' }]);
    expect(selectionItems(ELEMENTS, {})).toEqual([]);
  });

  it('sets and clears links and bumps the version only where something changed', () => {
    const next = withLinks(ELEMENTS, { box: '/tasks?task=t-1', free: '/tasks?task=t-9', plain: '' });
    expect(next[0]).toMatchObject({ id: 'box', link: '/tasks?task=t-1', version: 4 });
    expect(next[2]).toBe(ELEMENTS[2]);
    expect(next[3]).toBe(ELEMENTS[3]);
    expect(withLinks(next, { box: '' })[0]).toMatchObject({ link: null, version: 5 });
  });

  it('saves only living elements, used images and the view', () => {
    const scene = buildScene(
      ELEMENTS,
      { zoom: { value: 2 }, scrollX: 5, selectedElementIds: { box: true }, collaborators: new Map() },
      { f1: { dataURL: 'a' }, alt: { dataURL: 'b' } },
    );
    expect(scene.elements.map((el) => el.id)).toEqual(['box', 'boxText', 'free', 'plain', 'img']);
    expect(scene.appState).toEqual({ zoom: { value: 2 }, scrollX: 5 });
    expect(Object.keys(scene.files)).toEqual(['f1']);
  });

  it('fingerprint changes with edits and deletions but not with deleted leftovers', () => {
    const before = sceneFingerprint(ELEMENTS);
    expect(sceneFingerprint(ELEMENTS.filter((el) => el.id !== 'gone'))).toBe(before);
    expect(sceneFingerprint(withLinks(ELEMENTS, { box: 'x' }))).not.toBe(before);
    expect(sceneFingerprint(ELEMENTS.map((el) => (el.id === 'plain' ? { ...el, isDeleted: true } : el)))).not.toBe(before);
  });

  it('formats sizes', () => {
    expect([formatBytes(512), formatBytes(20480), formatBytes(2.5 * 1024 * 1024)]).toEqual(['512 B', '20 KB', '2,5 MB']);
  });
});
