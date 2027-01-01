import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { uploadAttachmentOnce } from './uploadAttachmentOnce';
import { uploadTaskFiles } from './uploadTaskFiles';

/** Server, der jedes Bild speichert. `broken` legt fest, welche Antworten unterwegs verloren gehen. */
interface Stored { id: string; filename: string; size_bytes: number; url: string; bytes: ArrayBuffer }
let stored: Stored[];
let posts: string[];
let broken: { post?: () => Response; list?: () => Response; file?: () => Response };
let storing: boolean;

const badGateway = () => new Response('<html><center>nginx</center></html>', { status: 502, headers: { 'Content-Type': 'text/html' } });
const json = (data: unknown) => new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } });
const image = (name: string, content = 'inhalt') => new File([content], name, { type: 'image/png' });

beforeEach(() => {
  stored = [];
  posts = [];
  broken = {};
  storing = true;
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (options?.method === 'POST') {
      const file = (options.body as FormData).get('file') as File;
      posts.push(file.name);
      const entry = { id: `a${stored.length}`, filename: file.name, size_bytes: file.size, url: `/api/v1/tasks/attachments/a${stored.length}/file`, bytes: await file.arrayBuffer() };
      if (storing) stored.push(entry);
      return broken.post?.() ?? json(entry);
    }
    const file = stored.find((entry) => url.endsWith(entry.url));
    if (file) return broken.file?.() ?? new Response(file.bytes, { headers: { 'Content-Type': 'image/png' } });
    return broken.list?.() ?? json(stored);
  }));
});
afterEach(() => vi.unstubAllGlobals());

describe('uploadTaskFiles nach einer unklaren Antwort (TW-863)', () => {
  it('502, aber gespeichert: gilt als hochgeladen', async () => {
    broken.post = badGateway;
    expect(await uploadTaskFiles('t-1', [image('eins.png'), image('zwei.png', 'anders')])).toEqual({ unsentFiles: [], reason: '' });
    expect(posts).toEqual(['eins.png', 'zwei.png']);
  });

  it('lässt sich das erst später prüfen, lädt der nächste Versuch das Bild kein zweites Mal hoch', async () => {
    const file = image('eins.png');
    broken = { post: () => { throw new TypeError('Failed to fetch'); }, list: badGateway };
    expect((await uploadTaskFiles('t-1', [file])).unsentFiles).toEqual([file]);
    // Weiter ungeklärt: nicht von selbst wiederholen
    broken.post = undefined;
    const unclear = await uploadTaskFiles('t-1', [file]);
    expect(unclear.unsentFiles).toEqual([file]);
    expect(unclear.reason).toContain('vielleicht noch gespeichert');
    broken.list = undefined;
    broken.file = () => new Response('<html>gesperrt</html>', { headers: { 'Content-Type': 'text/html' } });
    expect((await uploadTaskFiles('t-1', [file])).unsentFiles).toEqual([file]);
    broken.file = undefined;
    expect((await uploadTaskFiles('t-1', [file])).unsentFiles).toEqual([]);
    expect(posts).toEqual(['eins.png']);
  });

  it('fehlt das Bild beim Abgleich, läuft die erste Anfrage vielleicht noch: „Speichern“ wartet, lädt die übrigen Bilder aber hoch', async () => {
    const file = image('eins.png');
    broken.post = badGateway;
    storing = false;
    expect((await uploadTaskFiles('t-1', [file])).unsentFiles).toEqual([file]);
    broken.post = undefined;
    storing = true;
    const second = await uploadTaskFiles('t-1', [file, image('zwei.png', 'anders')]);
    expect(second.unsentFiles).toEqual([file]);
    expect(second.reason).toContain('vielleicht noch gespeichert');
    expect(posts).toEqual(['eins.png', 'zwei.png']);
    // Jetzt ist die erste Anfrage im Backend fertig
    stored.push({ id: 'spät', filename: file.name, size_bytes: file.size, url: '/api/v1/tasks/attachments/spaet/file', bytes: await file.arrayBuffer() });
    expect((await uploadTaskFiles('t-1', [file])).unsentFiles).toEqual([]);
    expect(posts).toHaveLength(2);
  });

  it('der ausdrückliche Versuch gleicht erst ab und lädt dann hoch, auch neben einem anderen Bild mit gleichem Namen und gleicher Größe', async () => {
    await uploadTaskFiles('t-1', [image('eins.png', 'aaa')]);
    const file = image('eins.png', 'bbb');
    const target = { task_id: 't-1' };
    broken.post = badGateway;
    storing = false;
    await expect(uploadAttachmentOnce(file, target)).rejects.toThrow();
    // Auch eine klare Absage des zweiten Versuchs klärt nicht, was aus dem ersten wurde
    broken.post = () => new Response('{"detail":"Nein."}', { status: 400 });
    await expect(uploadAttachmentOnce(file, target, true)).rejects.toThrow('Nein.');
    await expect(uploadAttachmentOnce(file, target)).rejects.toThrow('vielleicht noch gespeichert');
    expect(posts).toHaveLength(3);
    broken.post = undefined;
    storing = true;
    await uploadAttachmentOnce(file, target, true);
    expect(posts).toHaveLength(4);
    expect(stored).toHaveLength(2);
  });

  it('eine klare Absage braucht keinen Abgleich', async () => {
    storing = false;
    broken = { post: () => new Response('{"detail":"Kein gültiges Bild."}', { status: 400 }), list: badGateway };
    const file = image('eins.png');
    expect((await uploadTaskFiles('t-1', [file])).reason).toContain('Kein gültiges Bild.');
    await uploadTaskFiles('t-1', [file]);
    expect(posts).toHaveLength(2);
  });
});
