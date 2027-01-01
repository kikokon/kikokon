import { describe, expect, it } from 'vitest';
import type { SbomComponent } from '../types';
import {
  filterSbomComponents,
  sbomDownloadFilename,
  sbomLicenseIssueReason,
  sbomLicenseOptions,
  sortSbomComponents,
} from './sbomComponents';

const comp = (name: string, license: string, vulns: SbomComponent['vulnerabilities'] = []): SbomComponent => ({
  name,
  version: '1.0.0',
  type: 'library',
  license,
  purl: `pkg:npm/${name}@1.0.0`,
  vulnerabilities: vulns,
});

const LIST = [
  comp('react', 'MIT'),
  comp('django', 'BSD-3-Clause', [{ id: 'CVE-2026-1', severity: 'HIGH' }]),
  comp('lodash', 'MIT', [{ id: 'CVE-2026-2', severity: 'CRITICAL' }, { id: 'CVE-2026-3', severity: 'LOW' }]),
  comp('mystery', ''),
];

describe('sbomComponents (TW-470)', () => {
  it('sucht in Name, Lizenz, purl und CVE-IDs', () => {
    expect(filterSbomComponents(LIST, { search: 'reac', license: '', severity: '' }).map((c) => c.name)).toEqual(['react']);
    expect(filterSbomComponents(LIST, { search: 'cve-2026-1', license: '', severity: '' }).map((c) => c.name)).toEqual(['django']);
  });

  it('filtert nach Lizenz inkl. „Keine Angabe“', () => {
    expect(filterSbomComponents(LIST, { search: '', license: 'MIT', severity: '' }).map((c) => c.name)).toEqual(['react', 'lodash']);
    expect(filterSbomComponents(LIST, { search: '', license: 'Keine Angabe', severity: '' }).map((c) => c.name)).toEqual(['mystery']);
    expect(sbomLicenseOptions(LIST)).toEqual(['BSD-3-Clause', 'MIT', 'Keine Angabe']);
  });

  it('filtert Lizenz-Hinweise und nennt den Grund', () => {
    const noted = [{ ...comp('ohne', ''), license_issue: true }, { ...comp('gpl', 'GPL-3.0-only'), license_issue: true }, ...LIST];
    const filter = { search: '', license: '', severity: '' as const };
    expect(filterSbomComponents(noted, { ...filter, onlyLicenseIssues: true }).map((c) => c.name)).toEqual(['ohne', 'gpl']);
    expect(filterSbomComponents(noted, filter)).toHaveLength(6);
    expect(noted.map(sbomLicenseIssueReason).slice(0, 3)).toEqual(['keine Lizenzangabe im Paket', 'nicht auf der Positivliste', '']);
  });

  it('filtert nach Schweregrad, mit und ohne CVE', () => {
    expect(filterSbomComponents(LIST, { search: '', license: '', severity: 'LOW' }).map((c) => c.name)).toEqual(['lodash']);
    expect(filterSbomComponents(LIST, { search: '', license: '', severity: 'ANY' }).map((c) => c.name)).toEqual(['django', 'lodash']);
    expect(filterSbomComponents(LIST, { search: '', license: '', severity: 'NONE' }).map((c) => c.name)).toEqual(['react', 'mystery']);
  });

  it('sortiert schwere CVEs nach oben und baut einen sicheren Dateinamen', () => {
    expect(sortSbomComponents(LIST).map((c) => c.name)).toEqual(['lodash', 'django', 'mystery', 'react']);
    expect(sbomDownloadFilename('Mein Projekt/Ä', 'abc1234def567890')).toBe('sbom-Mein-Projekt-abc1234def56.cdx.json');
  });
});
