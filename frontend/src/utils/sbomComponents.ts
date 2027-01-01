import type { SbomComponent, SbomSeverity } from '../types';

/** TW-470: Schweregrad-Filter der SBOM-Liste ('' = alle, 'NONE' = ohne CVE, 'ANY' = mit CVE) */
export type SbomSeverityFilter = '' | 'ANY' | 'NONE' | SbomSeverity;

export const SBOM_SEVERITY_ORDER: SbomSeverity[] = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'UNKNOWN'];

export const SBOM_SEVERITY_LABELS: Record<SbomSeverity, string> = {
  CRITICAL: 'Kritisch',
  HIGH: 'Hoch',
  MEDIUM: 'Mittel',
  LOW: 'Niedrig',
  UNKNOWN: 'Unbekannt',
};

export const NO_LICENSE_LABEL = 'Keine Angabe';

export function sbomLicenseLabel(component: SbomComponent): string {
  return component.license?.trim() || NO_LICENSE_LABEL;
}

/** Warum eine Komponente als Lizenz-Hinweis zählt ('' = kein Hinweis) */
export function sbomLicenseIssueReason(component: SbomComponent): string {
  if (component.license_issue !== true) return '';
  return component.license?.trim() ? 'nicht auf der Positivliste' : 'keine Lizenzangabe im Paket';
}

/** Höchster Schweregrad einer Komponente (null = keine CVE) */
export function highestSbomSeverity(component: SbomComponent): SbomSeverity | null {
  const found = new Set(component.vulnerabilities.map((v) => v.severity));
  return SBOM_SEVERITY_ORDER.find((sev) => found.has(sev)) ?? null;
}

/** Alle vorkommenden Lizenzen, alphabetisch, „Keine Angabe“ am Ende */
export function sbomLicenseOptions(components: SbomComponent[]): string[] {
  const labels = new Set(components.map(sbomLicenseLabel));
  const hasNone = labels.delete(NO_LICENSE_LABEL);
  const sorted = [...labels].sort((a, b) => a.localeCompare(b, 'de'));
  return hasNone ? [...sorted, NO_LICENSE_LABEL] : sorted;
}

export interface SbomFilter {
  search: string;
  license: string;
  severity: SbomSeverityFilter;
  /** Nur Komponenten mit Lizenz-Hinweis */
  onlyLicenseIssues?: boolean;
}

function matchesSeverity(component: SbomComponent, severity: SbomSeverityFilter): boolean {
  if (!severity) return true;
  if (severity === 'NONE') return component.vulnerabilities.length === 0;
  if (severity === 'ANY') return component.vulnerabilities.length > 0;
  return component.vulnerabilities.some((v) => v.severity === severity);
}

export function filterSbomComponents(components: SbomComponent[], filter: SbomFilter): SbomComponent[] {
  const term = filter.search.trim().toLowerCase();
  return components.filter((component) => {
    if (filter.onlyLicenseIssues && component.license_issue !== true) return false;
    if (filter.license && sbomLicenseLabel(component) !== filter.license) return false;
    if (!matchesSeverity(component, filter.severity)) return false;
    if (!term) return true;
    const haystack = [
      component.name,
      component.version,
      component.license,
      component.purl,
      component.type,
      ...component.vulnerabilities.map((v) => v.id),
    ];
    return haystack.some((value) => (value || '').toLowerCase().includes(term));
  });
}

/** Sortierung: Komponenten mit schweren CVEs zuerst, dann nach Name */
export function sortSbomComponents(components: SbomComponent[]): SbomComponent[] {
  const rank = (c: SbomComponent) => {
    const sev = highestSbomSeverity(c);
    return sev ? SBOM_SEVERITY_ORDER.indexOf(sev) : SBOM_SEVERITY_ORDER.length;
  };
  return [...components].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name, 'de'));
}

export function sbomDownloadFilename(ownerName: string, commitSha: string): string {
  const slug = ownerName.replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60) || 'sbom';
  const sha = commitSha.replace(/[^A-Za-z0-9]/g, '').slice(0, 12);
  return `sbom-${slug}${sha ? `-${sha}` : ''}.cdx.json`;
}
