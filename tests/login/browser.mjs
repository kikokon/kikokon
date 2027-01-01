#!/usr/bin/env node
/**
 * Browser-Test unter einem Unterpfad (TW-848), ohne weitere Pakete. Braucht Node ab 22.2 und einen Browser auf Basis von Chromium:
 *
 *     KIKOKON_BROWSER=/pfad/zum/browser node tests/login/browser.mjs https://portal.example.org/org.example.kikokon-t/ [<zweite Installation>]
 *
 * Legt in der ersten Installation ein Projekt, einen Task und ein Whiteboard an und löscht sie am Ende. Dafür braucht es die Rolle ADMIN.
 * Zugangsdaten nimmt der Test nicht an: Mit KIKOKON_BROWSER_SICHTBAR=1 öffnet er ein Fenster und wartet, bis du angemeldet bist.
 * KIKOKON_BROWSER_OPTIONEN: weitere Schalter für den Browser, getrennt durch Semikolon. Beschreibung: docs/mitentwickeln/entwicklung.md.
 */
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { deflateSync, crc32 } from 'node:zlib';

const SEITEN = ['/', '/tasks', '/inbox', '/incidents', '/projects', '/applications', '/code-map', '/specs', '/whiteboards', '/docs', '/servicedesk',
  '/verarbeitungsverzeichnis', '/schwachstellen', '/compliance', '/ai', '/ai?tab=help&standalone=1', '/pulse', '/logs', '/settings', '/settings/users'];
// Speichert die Zeichenbibliothek selbst (docs/installation/organisation.md, Abschnitt 11)
const FREMDE_SCHLUESSEL = ['mermaid-to-excalidraw'];
// Hinweis neuer Browser zu einer alten Funktion der Zeichenbibliothek, ohne Folgen
const HARMLOS = /Permissions policy violation: unload is not allowed/;
const SPERRSEITE = '<html><head><title>Request Rejected</title></head><body>The requested URL was rejected.</body></html>';

const sichtbar = process.env.KIKOKON_BROWSER_SICHTBAR === '1';
const programm = process.env.KIKOKON_BROWSER ?? '';
const adressen = process.argv.slice(2).map((text) => {
  const url = new URL(text);
  return { herkunft: url.origin, pfad: url.pathname.replace(/\/+$/, '') };
});
if (!adressen.length || adressen.length > 2 || adressen.some((a) => !a.pfad) || !existsSync(programm)) {
  console.error('Aufruf: KIKOKON_BROWSER=<Browser> node tests/login/browser.mjs <Adresse mit Unterpfad> [<zweite Adresse mit Unterpfad>]');
  process.exit(2);
}
const [eins, zwei] = adressen;
const wurzel = ({ herkunft, pfad }) => herkunft + pfad;

const pause = (ms) => new Promise((fertig) => { setTimeout(fertig, ms); });
const text = (wert) => JSON.stringify(wert);
function gleich(was, erwartet, erhalten) {
  if (text(erwartet) !== text(erhalten)) throw new Error(`${was}: erwartet ${text(erwartet)}, erhalten ${text(erhalten)}`);
}

// --- Browser mit eigenem Wegwerfprofil, gesteuert über das DevTools-Protokoll ---

const profil = mkdtempSync(path.join(tmpdir(), 'kikokon-browsertest-'));
const browser = spawn(programm, [
  ...(sichtbar ? [] : ['--headless=new']), '--remote-debugging-port=0', `--user-data-dir=${profil}`, '--no-first-run', '--no-default-browser-check',
  '--window-size=1400,1000', ...(process.env.KIKOKON_BROWSER_OPTIONEN ?? '').split(';').filter(Boolean), 'about:blank',
], { stdio: 'ignore' });
let startfehler = '';
browser.on('error', (grund) => { startfehler = grund.message; });
// Auch nach Strg+C oder einem Fehler bleibt kein Browser stehen
process.on('exit', () => { browser.kill(); });
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => process.exit(1));

let leitung;
let nummer = 0;
const offen = new Map(); // Befehle ohne Antwort
const laufend = new Set(); // Netzwerkanfragen
let gesehen = { anfragen: [], fehler: [] };
let umleiten = null; // liefert für eine Anfrage eine erfundene Antwort

function empfange({ data }) {
  const { id, method, params, result, error } = JSON.parse(data);
  if (id) {
    const { fertig, gescheitert } = offen.get(id);
    offen.delete(id);
    if (error) gescheitert(new Error(error.message));
    else fertig(result);
  } else if (method === 'Network.requestWillBeSent') {
    laufend.add(params.requestId);
    gesehen.anfragen.push(params.request.url);
  } else if (method === 'Network.webSocketCreated') gesehen.anfragen.push(params.url);
  else if (method === 'Network.loadingFinished' || method === 'Network.loadingFailed') laufend.delete(params.requestId);
  else if (method === 'Network.responseReceived' && params.response.status >= 400) gesehen.fehler.push(`HTTP ${params.response.status} ${params.response.url}`);
  else if (method === 'Runtime.exceptionThrown') gesehen.fehler.push(params.exceptionDetails.exception?.description ?? params.exceptionDetails.text);
  else if (method === 'Runtime.consoleAPICalled' && params.type === 'error') {
    gesehen.fehler.push(`Konsole: ${params.args.map((a) => a.value ?? a.description ?? '').join(' ')}`);
  } else if (method === 'Log.entryAdded' && params.entry.level === 'error') gesehen.fehler.push(`Browser: ${params.entry.text} ${params.entry.url ?? ''}`);
  else if (method === 'Fetch.requestPaused') {
    const antwort = umleiten?.(params.request);
    void (antwort
      ? befehl('Fetch.fulfillRequest', {
        requestId: params.requestId, responseCode: antwort.code, body: Buffer.from(antwort.inhalt).toString('base64'),
        responseHeaders: [{ name: 'Content-Type', value: antwort.art }],
      })
      : befehl('Fetch.continueRequest', { requestId: params.requestId }));
  }
}

function befehl(method, params = {}) {
  nummer += 1;
  const id = nummer;
  return new Promise((fertig, gescheitert) => {
    offen.set(id, { fertig, gescheitert });
    leitung.send(JSON.stringify({ id, method, params }));
  });
}

async function verbinde() {
  const datei = path.join(profil, 'DevToolsActivePort');
  for (let versuch = 0; versuch < 100; versuch += 1) {
    if (startfehler) throw new Error(`Der Browser startet nicht: ${startfehler}`);
    const port = existsSync(datei) ? readFileSync(datei, 'utf8').split('\n')[0] : '';
    const ziele = port ? await fetch(`http://127.0.0.1:${port}/json`).then((r) => r.json(), () => []) : [];
    const seite = ziele.find((ziel) => ziel.type === 'page');
    if (seite) {
      leitung = new WebSocket(seite.webSocketDebuggerUrl);
      leitung.onmessage = empfange;
      await new Promise((fertig, gescheitert) => { leitung.onopen = fertig; leitung.onerror = gescheitert; });
      for (const bereich of ['Page', 'Network', 'Runtime', 'Log', 'DOM']) await befehl(`${bereich}.enable`);
      return;
    }
    await pause(200);
  }
  throw new Error('Der Browser ist nicht erreichbar.');
}

/** Wertet einen Ausdruck in der Seite aus. */
async function js(ausdruck) {
  const { result, exceptionDetails } = await befehl('Runtime.evaluate', { expression: ausdruck, awaitPromise: true, returnByValue: true, userGesture: true });
  if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
  return result.value;
}

async function warte(was, ausdruck, ms = 15_000) {
  for (const ende = Date.now() + ms; Date.now() < ende;) {
    const wert = await js(ausdruck).catch(() => null); // Beim Seitenwechsel gibt es kurz keine Seite
    if (wert) return wert;
    await pause(100);
  }
  throw new Error(`${was}: nicht innerhalb von ${ms / 1000} s. Auf der Seite steht: ${(await js('document.body.innerText').catch(() => '')).slice(0, 300)}`);
}

/** Wartet, bis eine halbe Sekunde lang keine Anfrage läuft. */
async function ruhe() {
  let still = Date.now();
  for (const ende = Date.now() + 20_000; Date.now() < ende && Date.now() - still < 500;) {
    if (laufend.size) still = Date.now();
    await pause(50);
  }
}

async function oeffne(adresse, bereit = 'document.getElementById("root")?.innerText.length > 200') {
  laufend.clear();
  await befehl('Page.navigate', { url: adresse });
  await warte(`Seite ${adresse}`, `location.href !== 'about:blank' && document.readyState === 'complete' && ${bereit}`);
  await ruhe();
}

const KNOPF = (name) => `[...document.querySelectorAll('button, [role=menuitem] a, a')].filter((e) => e.offsetParent && !e.disabled).find((e) => e.innerText.trim() === ${text(name)})`;
async function klicke(name, ausdruck = KNOPF(name)) {
  await warte(`Schaltfläche „${name}“`, `Boolean(${ausdruck})`);
  await js(`(${ausdruck}).click()`);
}

/** Schreibt wie eine Person in das Feld, damit die Oberfläche die Eingabe bemerkt. */
async function tippe(feld, wert) {
  await warte(feld, `Boolean(document.querySelector(${text(feld)}))`);
  await js(`document.querySelector(${text(feld)}).focus()`);
  await befehl('Input.insertText', { text: wert });
}

/** Aufruf der API aus der Seite heraus, mit ihren Cookies. */
async function api(ort, methode, pfad, inhalt) {
  const { code, daten } = await js(`(async () => {
    const token = document.cookie.match(/(?:^|;\\s*)csrftoken=([^;]+)/)?.[1] ?? '';
    const r = await fetch(${text(`${ort.pfad}/api/v1${pfad}`)}, {
      method: ${text(methode)}, headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token }, body: ${inhalt ? text(JSON.stringify(inhalt)) : 'undefined'},
    });
    return { code: r.status, daten: await r.json().catch(() => null) };
  })()`);
  if (code >= 300) throw new Error(`${methode} ${pfad}: HTTP ${code} ${text(daten)}`);
  return daten;
}

/** Alles, was seit dem letzten Aufruf über das Netz ging oder in der Konsole stand. */
function auswertung(ort) {
  const { anfragen, fehler } = gesehen;
  gesehen = { anfragen: [], fehler: [] };
  const netz = anfragen.filter((url) => /^(https?|wss?):/.test(url));
  return { zahl: netz.length, ausserhalb: [...new Set(netz.filter((url) => !url.startsWith(`${wurzel(ort)}/`)))], fehler: [...new Set(fehler)].map((f) => f.slice(0, 300)) };
}

let gescheitert = 0;
let gezaehlt = 0;
async function pruefe(name, ort, ablauf, { erlaubt = () => false } = {}) {
  auswertung(ort);
  try {
    await ablauf();
    await ruhe();
    const { zahl, ausserhalb, fehler } = auswertung(ort);
    gezaehlt += zahl;
    gleich('Anfragen außerhalb des Unterpfads', [], ausserhalb.filter((url) => !erlaubt(url)));
    gleich('Fehler im Browser', [], fehler.filter((f) => !HARMLOS.test(f) && !erlaubt(f)));
    console.log(`ok      ${name} (${zahl} Anfragen)`);
  } catch (grund) {
    gescheitert += 1;
    console.log(`FEHLER  ${name}\n        ${grund.message}`);
  } finally {
    umleiten = null;
    await befehl('Fetch.disable').catch(() => undefined);
  }
}

async function antworteStatt(passt, antwort) {
  umleiten = (anfrage) => (passt(anfrage) ? antwort : null);
  await befehl('Fetch.enable', { patterns: [{ urlPattern: '*' }] });
}

/** Bild mit 8 × 8 Punkten. */
function bild() {
  const teil = (art, inhalt) => {
    const kern = Buffer.concat([Buffer.from(art), inhalt]);
    const zahl = (wert) => { const b = Buffer.alloc(4); b.writeUInt32BE(wert); return b; };
    return Buffer.concat([zahl(inhalt.length), kern, zahl(crc32(kern))]);
  };
  return Buffer.concat([
    Buffer.from('\x89PNG\r\n\x1a\n', 'latin1'), teil('IHDR', Buffer.from([0, 0, 0, 8, 0, 0, 0, 8, 8, 0, 0, 0, 0])),
    teil('IDAT', deflateSync(Buffer.alloc(72, 0x7f).map((wert, i) => (i % 9 ? wert : 0)))), teil('IEND', Buffer.alloc(0)),
  ]);
}

/** Adressen in der Seite, die am Unterpfad vorbeiführen. */
const FALSCHE_ADRESSEN = (ort) => `[...document.querySelectorAll('a[href], img[src], form[action], link[href], script[src]')]
  .map((e) => e.getAttribute('href') ?? e.getAttribute('src') ?? e.getAttribute('action'))
  .filter((u) => /^\\/(?!\\/)/.test(u) && !u.startsWith(${text(`${ort.pfad}/`)}))`;

const SPEICHER = '[...Object.keys(localStorage), ...Object.keys(sessionStorage)].sort()';
const STAND = (ort) => `Object.entries(localStorage).filter(([k]) => k.startsWith(${text(`${ort.pfad}:`)})).map((e) => e.join('=')).sort()`;

async function warteAufAnmeldung(ort) {
  await befehl('Page.navigate', { url: `${wurzel(ort)}/` });
  const angemeldet = `(async () => (await (await fetch(${text(`${ort.pfad}/api/v1/auth/status`)}, { redirect: 'manual' })).json()).role ?? '')()`;
  const rolle = await warte(sichtbar ? 'Anmeldung im Fenster' : 'Anmeldung. Mit KIKOKON_BROWSER_SICHTBAR=1 kannst du dich selbst anmelden', angemeldet, sichtbar ? 300_000 : 15_000);
  if (rolle !== 'ADMIN') console.log(`Hinweis: Rolle ${rolle}. Ohne ADMIN fehlen einige Seiten, und das Aufräumen kann scheitern.`);
}

async function alles() {
  await verbinde();
  await warteAufAnmeldung(eins);
  const kennung = `Browsertest ${Date.now()}`;
  let projekt;
  let task;
  let board;
  try {
    await oeffne(`${wurzel(eins)}/`);
    projekt = await api(eins, 'POST', '/projects/', { name: kennung });
    task = await api(eins, 'POST', '/tasks', { title: kennung, project_id: projekt.id });

    for (const seite of SEITEN) {
      await pruefe(`Seite ${seite}, geladen und neu geladen`, eins, async () => {
        await oeffne(wurzel(eins) + seite);
        await js('window.vorher = true');
        await befehl('Page.reload');
        await warte('Neuladen', '!window.vorher && document.readyState === "complete" && document.getElementById("root")?.innerText.length > 200');
        await ruhe();
        gleich('Seite liegt unter dem Pfad', true, (await js('location.pathname')).startsWith(`${eins.pfad}/`));
        gleich('Adressen in der Seite', [], await js(FALSCHE_ADRESSEN(eins)));
      });
    }

    await pruefe('Klick im Menü und zurück', eins, async () => {
      await oeffne(`${wurzel(eins)}/`);
      await js(`document.querySelector('a[href=${text(`${eins.pfad}/tasks`)}]').click()`);
      await warte('Aufgaben', `location.pathname === ${text(`${eins.pfad}/tasks`)}`);
      await js('history.back()');
      await warte('Startseite', `location.pathname === ${text(`${eins.pfad}/`)}`);
    });

    await pruefe(`Kurzlink /${task.task_key}`, eins, async () => {
      await oeffne(`${wurzel(eins)}/${task.task_key}`);
      await warte('Weiterleitung zum Task', `location.pathname === ${text(`${eins.pfad}/tasks`)}`);
      await warte('Task geöffnet', `document.querySelector('#title')?.value === ${text(kennung)}`);
    });

    let anhang;
    await pruefe('Upload im Task und Download', eins, async () => {
      await oeffne(`${wurzel(eins)}/tasks?task=${task.id}`);
      await warte('Dialog', 'Boolean(document.querySelector("#title") && document.querySelector("input[type=file]"))');
      const datei = path.join(profil, 'testbild.png');
      writeFileSync(datei, bild());
      const { root } = await befehl('DOM.getDocument');
      const { nodeId } = await befehl('DOM.querySelector', { nodeId: root.nodeId, selector: 'input[type=file]' });
      await befehl('DOM.setFileInputFiles', { nodeId, files: [datei] });
      await warte('Vorschau', '[...document.querySelectorAll("img")].some((i) => /attachments/.test(i.src) && i.naturalWidth === 8)');
      [anhang] = await api(eins, 'GET', `/tasks/attachments?task_id=${task.id}`);
      gleich('Name', 'testbild.png', anhang.filename);
      gleich('Größe nach dem Download', bild().length, await js(`fetch(${text(eins.pfad + anhang.url)}).then((r) => r.arrayBuffer()).then((b) => b.byteLength)`));
    });

    await pruefe('Bild in einem Text', eins, async () => {
      await api(eins, 'POST', '/collaboration/comments', { task_id: task.id, content: `![bild](${anhang.url})\n\n[Task](/tasks?task=${task.id})` });
      await oeffne(`${wurzel(eins)}/tasks?task=${task.id}`);
      const imText = `document.querySelector('img[alt="bild"]')`;
      await warte('Bild im Kommentar', `Boolean(${imText})`);
      await js(`${imText}.scrollIntoView()`);
      await warte('Bild geladen', `${imText}.naturalWidth === 8`);
      gleich('Adressen in der Seite', [], await js(FALSCHE_ADRESSEN(eins)));
    });

    await pruefe('Whiteboard: öffnen, zeichnen, speichern', eins, async () => {
      board = await api(eins, 'POST', '/whiteboards', { title: kennung, project_id: projekt.id });
      await oeffne(`${wurzel(eins)}/whiteboards?board=${board.id}`, 'Boolean(document.querySelector("canvas.interactive"))');
      const [x, y] = await js(`(() => { const c = document.querySelector('canvas.interactive'); c.scrollIntoView(); const r = c.getBoundingClientRect(); return [r.x + r.width / 2, Math.min(r.y + r.height / 2, innerHeight - 150)]; })()`);
      const maus = (type, dx = 0) => befehl('Input.dispatchMouseEvent', { type, x: x + dx, y: y + dx, button: 'left', buttons: type === 'mouseReleased' ? 0 : 1, clickCount: 1 });
      await js('document.querySelector("[data-testid=toolbar-rectangle]").click()');
      await maus('mousePressed');
      await maus('mouseMoved', 30);
      await maus('mouseMoved', 60);
      await maus('mouseReleased', 60);
      await klicke('Speichern');
      await warte('Gespeichert', '[...document.querySelectorAll("button")].some((b) => b.innerText.trim() === "Gespeichert")');
      gleich('gespeicherte Formen', ['rectangle'], (await api(eins, 'GET', `/whiteboards/${board.id}/scene`)).scene.elements.map((e) => e.type));
    });

    const schreibt = ({ method, url }) => method === 'POST' && url === `${wurzel(eins)}/api/v1/tasks`;
    for (const [name, antwort, erwartet] of [
      ['Fremde HTML-403 beim Speichern: eigene Meldung mit Uhrzeit, Eingaben bleiben', { code: 403, art: 'text/html', inhalt: SPERRSEITE },
        /blockiert, bevor sie KIKokon erreicht hat \(HTTP 403, \d\d\.\d\d\.\d{4} \d\d:\d\d\)/],
      ['403 von KIKokon beim Speichern: deren Text, Eingaben bleiben', { code: 403, art: 'application/json', inhalt: '{"detail":"Dafür fehlt dir die Rolle.","app":"kikokon"}' },
        /Dafür fehlt dir die Rolle\./],
    ]) {
      await pruefe(name, eins, async () => {
        await oeffne(`${wurzel(eins)}/tasks`);
        await klicke('Neuer Task');
        await tippe('#title', 'Meine Eingabe');
        await antworteStatt(schreibt, antwort);
        await klicke('Speichern');
        const meldung = await warte('Meldung', 'document.querySelector(".p-toast-message")?.innerText');
        if (!erwartet.test(meldung) || /<|Request Rejected/.test(meldung)) throw new Error(`Meldung: ${meldung}`);
        gleich('Eingabe', 'Meine Eingabe', await js('document.querySelector("#title")?.value'));
      }, { erlaubt: (eintrag) => /\b403\b/.test(eintrag) });
    }

    if (zwei) {
      let vorher;
      await pruefe('Zweite Installation: eigener Speicher und eigene Cookies', zwei, async () => {
        vorher = await js(STAND(eins));
        gleich('Speicher der ersten nicht leer', true, vorher.length > 0);
        await js(`localStorage.setItem(${text(`${eins.pfad}:tw_theme`)}, 'dark')`);
        vorher = await js(STAND(eins));
        await warteAufAnmeldung(zwei);
        await oeffne(`${wurzel(zwei)}/tasks`);
        gleich('dunkles Aussehen gilt nur in der ersten', false, (await js('document.documentElement.dataset.theme')) === 'dark');
        gleich('Speicher der ersten unverändert', vorher, await js(STAND(eins)));
        const { cookies } = await befehl('Network.getAllCookies');
        const token = cookies.filter((c) => c.name === 'csrftoken' && adressen.some((a) => c.path === `${a.pfad}/`));
        gleich('csrftoken je Pfad', adressen.map((a) => `${a.pfad}/`).sort(), token.map((c) => c.path).sort());
        gleich('verschiedene Werte', 2, new Set(token.map((c) => c.value)).size);
      });
      await pruefe('Zurück in die erste: angemeldet, Speichern geht', eins, async () => {
        await oeffne(`${wurzel(eins)}/tasks`);
        gleich('dunkles Aussehen', 'dark', await js('document.documentElement.dataset.theme'));
        await api(eins, 'PUT', `/tasks/${task.id}`, { title: `${kennung} geändert` });
      });
    }
    await pruefe('Browser-Speicher: jeder Schlüssel gehört zu einem Unterpfad', eins, async () => {
      const schluessel = await js(SPEICHER);
      gleich('fremde Schlüssel', [], schluessel.filter((k) => !FREMDE_SCHLUESSEL.includes(k) && !adressen.some((a) => k.startsWith(`${a.pfad}:`))));
    });
  } finally {
    await oeffne(`${wurzel(eins)}/`).catch(() => undefined);
    for (const [pfad, da] of [['/whiteboards/', board], ['/tasks/', task], ['/projects/', projekt]]) {
      if (da) await api(eins, 'DELETE', pfad + da.id).catch((grund) => { gescheitert += 1; console.log(`FEHLER  Aufräumen: ${grund.message}`); });
    }
  }

  const { logout_url: abmelden } = await api(eins, 'GET', '/auth/status');
  await pruefe('Abmelden', eins, async () => {
    await oeffne(`${wurzel(eins)}/`);
    await klicke('Benutzermenü', 'document.querySelector(".tw-user-btn")');
    await klicke('Abmelden');
    await warte('Seite nach dem Abmelden', '!document.getElementById("root") || Boolean(document.querySelector("input[type=password]"))');
    // Danach ist das Portal oder der Anmeldedienst dran, außerhalb des Unterpfads
    if (abmelden) gleich(`Aufruf von ${abmelden}`, true, gesehen.anfragen.includes(/^https?:/.test(abmelden) ? abmelden : wurzel(eins) + abmelden));
  }, { erlaubt: () => Boolean(abmelden) });
}

let ergebnis = 1;
try {
  await alles();
  console.log(gescheitert ? `${gescheitert} Fehler.` : `Alle Prüfungen bestanden, ${gezaehlt} Anfragen ausgewertet.`);
  ergebnis = gescheitert ? 1 : 0;
} catch (grund) {
  console.log(`FEHLER  ${grund.message}`);
} finally {
  // Nur dieser Browser. Er beendet seine Unterprozesse selbst.
  if (leitung?.readyState === WebSocket.OPEN) await Promise.race([befehl('Browser.close').catch(() => undefined), pause(3000)]);
  if (browser.exitCode === null) await Promise.race([new Promise((fertig) => { browser.once('exit', fertig); }), pause(5000)]);
  if (browser.exitCode === null) browser.kill();
  try {
    rmSync(profil, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 });
  } catch (grund) {
    console.log(`Hinweis: ${profil} ließ sich nicht löschen (${grund.message}).`);
  }
}
process.exit(ergebnis);
