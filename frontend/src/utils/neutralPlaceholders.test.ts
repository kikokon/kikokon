import { describe, expect, it } from 'vitest';
import { DEFAULT_SYSTEM_SETTINGS } from '../context/SettingsContext';
import { PRIVATE_PATTERNS, findPrivate } from './privatePatterns';

const SOURCE_FILES = import.meta.glob<string>(
  ['../**/*.{ts,tsx}', '!../**/*.test.{ts,tsx}'],
  { query: '?raw', import: 'default', eager: true },
);

const FORBIDDEN_PATTERNS: Array<{ kind: string; pattern: RegExp }> = [
  {
    kind: 'private_ipv4',
    pattern: /\b(?:192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)\b/,
  },
  {
    kind: 'mac_address',
    pattern: /(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}/,
  },
  {
    kind: 'private_account_or_host',
    pattern: /Users[/\\]herbe|\/home\/runner|raspberry-pi\.local|hof-notfall|firma\.at|stadtwerke\.at/i,
  },
];

describe('TW-423: neutrale Platzhalter und Vorgabewerte im Frontend', () => {
  it('enthält keine privaten Adressen, MAC-Adressen oder Kontonamen in frontend/src außerhalb von Tests', () => {
    const entries = Object.entries(SOURCE_FILES);
    expect(entries.length).toBeGreaterThan(20);

    const offenders: string[] = [];
    for (const [file, content] of entries) {
      const lines = content.split(/\r?\n/);
      lines.forEach((line, idx) => {
        for (const { kind, pattern } of FORBIDDEN_PATTERNS) {
          if (pattern.test(line)) {
            offenders.push(`${file}:${idx + 1} [${kind}]: ${line.trim()}`);
          }
        }
        // Private Konten- und Landesnamen (TW-439) aus scripts/public-private-patterns.txt
        if (findPrivate(line).length) {
          offenders.push(`${file}:${idx + 1} [private_reference]: ${line.trim()}`);
        }
      });
    }

    expect(offenders).toEqual([]);
  });

  it('verwendet in DEFAULT_SYSTEM_SETTINGS leere statt privater Infrastruktur-Vorgaben', () => {
    expect(DEFAULT_SYSTEM_SETTINGS.worker_host).toBe('');
    expect(DEFAULT_SYSTEM_SETTINGS.forgejo_base_url).toBe('');
    expect(DEFAULT_SYSTEM_SETTINGS.default_username).toBe('');
  });
});

describe('TW-439: private Prüfbegriffe', () => {
  it('erkennt private Bezüge, sobald die private Musterdatei vorliegt', () => {
    if (!PRIVATE_PATTERNS.length) return; // öffentlicher Export: keine private Musterdatei
    // Zur Laufzeit zusammengesetzt, damit die Zeile selbst die Exportprüfung besteht.
    const privateLanIp = ['192', '168', '0', '1'].join('.');
    expect(findPrivate(`http://${privateLanIp}/`)).not.toEqual([]);
    expect(findPrivate('https://git.example.org/team/app')).toEqual([]);
  });
});
