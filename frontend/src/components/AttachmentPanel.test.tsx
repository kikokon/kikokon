import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AttachmentPanel } from './AttachmentPanel';
import { api } from '../api/client';

const notify = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notify }));

describe('AttachmentPanel – Vorschau vor dem Upload', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('zeigt lokale Dateien mit CSP-kompatiblen data-URLs an', async () => {
    // jsdom stellt die Blob-URL-Methoden des Browsers nicht bereit.
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL() { return 'blob:preview'; }
      static revokeObjectURL() {}
    });
    const file = new File(['image'], 'screenshot.png', { type: 'image/png' });
    render(<AttachmentPanel pendingFiles={[file]} />);

    expect(await screen.findByRole('img', { name: 'screenshot.png' }))
      .toHaveAttribute('src', 'data:image/png;base64,aW1hZ2U=');
  });

  it('TW-563: Entfernen- und Einfügen-Knöpfe haben die mobile 44-px-Trefferfläche', async () => {
    vi.spyOn(api, 'getAttachments').mockResolvedValue([
      { id: 'a1', filename: 'bild.png', url: 'data:image/png;base64,aW1hZ2U=' } as never,
    ]);
    render(<AttachmentPanel taskId="task-1" onInsertMarkdown={() => {}} />);
    expect(await screen.findByRole('button', { name: 'Als Bild in Text einfügen' })).toHaveClass('tw-touch-target');
    expect(screen.getByRole('button', { name: 'Entfernen' })).toHaveClass('tw-touch-target');
  });
});

describe('AttachmentPanel – gescheitertes Hochladen (TW-863)', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.clearAllMocks();
  });
  const image = (name: string) => new File(['x'], name, { type: 'image/png' });
  const pick = (...names: string[]) => fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
    target: { files: names.map(image) },
  });
  const retry = (name: string) => screen.getByRole('button', { name: `${name} erneut hochladen` });

  it('lädt jedes Bild einzeln und behält nur die gescheiterten zum erneuten Versuch', async () => {
    vi.spyOn(api, 'getAttachments').mockResolvedValue([]);
    const upload = vi.spyOn(api, 'uploadAttachment').mockImplementation(async (file) => {
      if (file.name !== 'zwei.png' && file.name !== 'drei.png') return {} as never;
      throw new Error('blockiert');
    });
    render(<AttachmentPanel threadId="thread-1" />);
    pick('eins.png', 'zwei.png', 'drei.png', 'vier.png');
    expect(await screen.findByText('zwei.png')).toBeInTheDocument();
    expect(screen.getByText('drei.png')).toBeInTheDocument();
    expect(screen.queryByText('eins.png')).toBeNull();
    expect(upload.mock.calls.map(([file]) => file.name)).toEqual(['eins.png', 'zwei.png', 'drei.png', 'vier.png']);
    await waitFor(() => expect(notify.error).toHaveBeenCalledWith(expect.stringMatching(/2 Bild\(er\) nicht hochgeladen.*blockiert/)));
    expect(notify.success).toHaveBeenCalledWith('2 Bild(er) angehängt.');

    upload.mockClear().mockResolvedValue({} as never);
    fireEvent.click(retry('drei.png'));
    await waitFor(() => expect(screen.queryByText('drei.png')).toBeNull());
    expect(upload.mock.calls.map(([file, target]) => [file.name, target.thread_id])).toEqual([['drei.png', 'thread-1']]);
    expect(screen.getByText('zwei.png')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Entfernen' }));
    expect(screen.queryByText('zwei.png')).toBeNull();
  });

  it('bleibt nach einem zweiten Fehler stehen', async () => {
    vi.spyOn(api, 'getAttachments').mockResolvedValue([]);
    const upload = vi.spyOn(api, 'uploadAttachment').mockRejectedValue(new Error('blockiert'));
    render(<AttachmentPanel ticketId="ticket-1" />);
    pick('eins.png');
    await screen.findByText('eins.png');
    await waitFor(() => expect(retry('eins.png')).toBeEnabled());
    fireEvent.click(retry('eins.png'));
    await waitFor(() => expect(notify.error).toHaveBeenCalledTimes(2));
    expect(upload).toHaveBeenCalledTimes(2);
    expect(await screen.findAllByText('eins.png')).toHaveLength(1);
  });

  it('gibt ein Bild nie an ein anderes Ziel weiter, auch wenn das Hochladen erst nach dem Wechsel scheitert', async () => {
    vi.spyOn(api, 'getAttachments').mockResolvedValue([]);
    let fail: (reason: Error) => void = () => {};
    vi.spyOn(api, 'uploadAttachment').mockImplementation(() => new Promise((_done, reject) => { fail = reject; }));
    const { rerender } = render(<AttachmentPanel threadId="thread-1" />);
    pick('eins.png');
    rerender(<AttachmentPanel threadId="thread-2" />);
    await act(async () => fail(new Error('blockiert')));
    expect(notify.error).toHaveBeenCalled();
    expect(screen.queryByText('eins.png')).toBeNull();
  });

  it('lädt die Liste auch neu, wenn alle Bilder scheitern, und behält sie, wenn das nicht geht', async () => {
    const stored = { id: 'a1', filename: 'eins.png', url: 'data:image/png;base64,aW1hZ2U=' } as never;
    const list = vi.spyOn(api, 'getAttachments').mockResolvedValueOnce([]).mockResolvedValueOnce([stored]).mockRejectedValue(new Error('blockiert'));
    vi.spyOn(api, 'uploadAttachment').mockRejectedValue(new Error('502'));
    render(<AttachmentPanel threadId="thread-1" />);
    pick('eins.png');
    // Trotz 502 gespeichert: Das Bild steht in der Liste und wartet zugleich noch
    expect(await screen.findByRole('button', { name: 'eins.png erneut hochladen' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/Bilder \(2\)/)).toBeInTheDocument());

    await waitFor(() => expect(retry('eins.png')).toBeEnabled());
    fireEvent.click(retry('eins.png'));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(retry('eins.png')).toBeEnabled());
    expect(screen.getByText(/Bilder \(2\)/)).toBeInTheDocument();
  });

  it('versucht ein ungeklärtes Bild nur auf ausdrücklichen Wunsch erneut, wenn sich die Liste nicht prüfen lässt', async () => {
    let posts = 0;
    vi.stubGlobal('fetch', vi.fn(async (_url: string, options?: RequestInit) => {
      if (options?.method === 'POST') posts += 1;
      return posts > 1 && options?.method === 'POST'
        ? new Response('{"id":"a1","filename":"eins.png","url":"/api/v1/x"}', { headers: { 'Content-Type': 'application/json' } })
        : new Response('<html><center>nginx</center></html>', { status: 502, headers: { 'Content-Type': 'text/html' } });
    }));
    render(<AttachmentPanel threadId="thread-1" />);
    pick('eins.png');
    await screen.findByText('eins.png');
    await waitFor(() => expect(retry('eins.png')).toBeEnabled());
    expect(posts).toBe(1);
    expect(screen.getByText(/vielleicht noch gespeichert/)).toBeInTheDocument();
    fireEvent.click(retry('eins.png'));
    await waitFor(() => expect(notify.success).toHaveBeenCalled());
    expect(posts).toBe(2);
    expect(screen.queryByText(/vielleicht noch gespeichert/)).toBeNull();
    vi.unstubAllGlobals();
  });

  it('fügt den Link nicht beim nächsten Ziel ein, wenn dieses während des Neuladens der Liste wechselt', async () => {
    const waiting: ((list: never[]) => void)[] = [];
    vi.spyOn(api, 'getAttachments').mockImplementation(() => new Promise((done) => { waiting.push(done as never); }));
    vi.spyOn(api, 'uploadAttachment').mockResolvedValue({ id: 'a1', filename: 'eins.png', url: '/a1' } as never);
    const insertA = vi.fn();
    const insertB = vi.fn();
    const { rerender } = render(<AttachmentPanel taskId="A" onInsertMarkdown={insertA} />);
    pick('eins.png');
    await waitFor(() => expect(waiting).toHaveLength(2));
    rerender(<AttachmentPanel taskId="B" onInsertMarkdown={insertB} />);
    await waitFor(() => expect(waiting).toHaveLength(3));
    const entry = (name: string) => ({ id: name, filename: name, url: 'data:image/png;base64,aW1hZ2U=' }) as never;
    await act(async () => waiting[2]([entry('von-B.png')]));
    // Beide Listen von A kommen zu spät
    await act(async () => { waiting[0]([entry('von-A.png')]); waiting[1]([entry('von-A.png')]); });
    await waitFor(() => expect(notify.success).toHaveBeenCalled());
    expect(insertA).not.toHaveBeenCalled();
    expect(insertB).not.toHaveBeenCalled();
    expect(screen.getByText('von-B.png')).toBeInTheDocument();
    expect(screen.queryByText('von-A.png')).toBeNull();
  });

  it('verliert kein Bild, wenn zwei kurz nacheinander dazukommen', () => {
    const change = vi.fn();
    render(<AttachmentPanel pendingFiles={[]} onPendingFilesChange={change} />);
    act(() => { pick('eins.png'); pick('zwei.png'); });
    expect(change.mock.lastCall?.[0].map((file: File) => file.name)).toEqual(['eins.png', 'zwei.png']);
  });

  it('zeigt die erste Liste auch dann, wenn das Neuladen nach dem Hochladen scheitert', async () => {
    let first: (list: never[]) => void = () => {};
    vi.spyOn(api, 'getAttachments').mockImplementationOnce(() => new Promise((done) => { first = done as never; })).mockRejectedValue(new Error('502'));
    vi.spyOn(api, 'uploadAttachment').mockResolvedValue({ id: 'a1', filename: 'eins.png', url: '/a1' } as never);
    render(<AttachmentPanel taskId="A" />);
    pick('eins.png');
    await waitFor(() => expect(notify.success).toHaveBeenCalled());
    await act(async () => first([{ id: 'a0', filename: 'vorhanden.png', url: 'data:image/png;base64,aW1hZ2U=' } as never]));
    expect(screen.getByText('vorhanden.png')).toBeInTheDocument();
  });

  it('eine überholte Liste desselben Ziels ersetzt die neuere nicht', async () => {
    const waiting: ((list: never[]) => void)[] = [];
    vi.spyOn(api, 'getAttachments').mockImplementation(() => new Promise((done) => { waiting.push(done as never); }));
    vi.spyOn(api, 'uploadAttachment').mockResolvedValue({ id: 'a1', filename: 'eins.png', url: '/a1' } as never);
    const insert = vi.fn();
    render(<AttachmentPanel taskId="A" onInsertMarkdown={insert} />);
    pick('eins.png');
    await waitFor(() => expect(waiting).toHaveLength(2));
    await act(async () => waiting[1]([{ id: 'a1', filename: 'eins.png', url: 'data:image/png;base64,aW1hZ2U=' } as never]));
    await act(async () => waiting[0]([]));
    expect(screen.getByText('eins.png')).toBeInTheDocument();
    expect(insert).toHaveBeenCalledWith('![eins.png](/a1)');
  });
});
