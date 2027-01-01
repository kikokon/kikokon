import type {
  ApplicationCriticality,
  ApplicationDependencyKind,
  ApplicationDependencyStatus,
  ApplicationOrigin,
  ApplicationServiceType,
  DummyProfile,
  ImplementationTemplateStatus,
} from '../types';

export type TagSeverity = 'info' | 'warning' | 'success' | 'secondary' | 'danger';

export function lifecycleLabel(status: string): string {
  switch (status) {
    case 'IN_DEVELOPMENT':
      return 'In Entwicklung';
    case 'ON_TEST':
      return 'Im Test';
    case 'IN_OPERATION':
      return 'In Betrieb';
    case 'PHASE_OUT':
      return 'Auslaufend';
    case 'RETIRED':
      return 'Außer Betrieb';
    default:
      return status;
  }
}

export function lifecycleSeverity(status: string): TagSeverity {
  switch (status) {
    case 'IN_DEVELOPMENT':
      return 'info';
    case 'ON_TEST':
      return 'warning';
    case 'IN_OPERATION':
      return 'success';
    case 'PHASE_OUT':
      return 'danger';
    case 'RETIRED':
      return 'secondary';
    default:
      return 'secondary';
  }
}

export const SERVICE_TYPE_OPTIONS: Array<{ label: string; value: ApplicationServiceType }> = [
  { label: 'Anwendung', value: 'APPLICATION' },
  { label: 'Wiederverwendbares Modul', value: 'MODULE' },
  { label: 'Server / Host', value: 'SERVER' },
  { label: 'Netzwerk', value: 'NETWORK' },
  { label: 'Firewall', value: 'FIREWALL' },
  { label: 'Web Application Firewall (WAF)', value: 'WAF' },
  { label: 'Identity Provider (IdP)', value: 'IDP' },
  { label: 'Zertifikat', value: 'CERTIFICATE' },
  { label: 'Datenbank', value: 'DATABASE' },
  { label: 'Gerät / Platine', value: 'DEVICE' },
  { label: 'Sonstiges', value: 'OTHER' },
];

export const LIFECYCLE_OPTIONS: Array<{ label: string; value: string }> = [
  { label: 'In Entwicklung', value: 'IN_DEVELOPMENT' },
  { label: 'Im Test', value: 'ON_TEST' },
  { label: 'In Betrieb', value: 'IN_OPERATION' },
  { label: 'Auslaufend', value: 'PHASE_OUT' },
  { label: 'Außer Betrieb', value: 'RETIRED' },
];

export const CRITICALITY_OPTIONS: Array<{ label: string; value: ApplicationCriticality }> = [
  { label: 'Niedrig', value: 'LOW' },
  { label: 'Mittel', value: 'MEDIUM' },
  { label: 'Hoch', value: 'HIGH' },
  { label: 'Kritisch', value: 'CRITICAL' },
];

export const DEPENDENCY_KIND_OPTIONS: Array<{ label: string; value: ApplicationDependencyKind }> = [
  { label: 'Nutzt (USES)', value: 'USES' },
  { label: 'Bindet Modul ein (EMBEDS)', value: 'EMBEDS' },
  { label: 'Läuft auf (RUNS_ON)', value: 'RUNS_ON' },
  { label: 'Geschützt durch (PROTECTED_BY)', value: 'PROTECTED_BY' },
  { label: 'Authentifiziert über (AUTHENTICATES_VIA)', value: 'AUTHENTICATES_VIA' },
];

export function serviceTypeLabel(type: string): string {
  return SERVICE_TYPE_OPTIONS.find((o) => o.value === type)?.label || type;
}

export function criticalityLabel(crit: string): string {
  return CRITICALITY_OPTIONS.find((o) => o.value === crit)?.label || crit;
}

export function criticalitySeverity(crit: string): TagSeverity {
  switch (crit) {
    case 'CRITICAL':
      return 'danger';
    case 'HIGH':
      return 'warning';
    case 'MEDIUM':
      return 'info';
    default:
      return 'secondary';
  }
}

export function originLabel(origin: ApplicationOrigin | string): string {
  switch (origin) {
    case 'MANUAL':
      return 'Manuell';
    case 'IMPORT':
      return 'Inventar-Import';
    case 'AI_LEARNED':
      return 'Von KI gelernt';
    case 'CMDB':
      return 'CMDB';
    default:
      return origin;
  }
}

export function dependencyKindLabel(kind: ApplicationDependencyKind | string): string {
  switch (kind) {
    case 'USES':
      return 'nutzt';
    case 'EMBEDS':
      return 'bindet Modul ein';
    case 'RUNS_ON':
      return 'läuft auf';
    case 'PROTECTED_BY':
      return 'geschützt durch';
    case 'AUTHENTICATES_VIA':
      return 'authentifiziert über';
    default:
      return kind;
  }
}

export function dependencyStatusLabel(status: ApplicationDependencyStatus | string): string {
  switch (status) {
    case 'PROPOSED':
      return 'Vorgeschlagen';
    case 'CONFIRMED':
      return 'Bestätigt';
    case 'REJECTED':
      return 'Verworfen';
    default:
      return status;
  }
}

export const DUMMY_PROFILE_OPTIONS: Array<{ label: string; value: DummyProfile }> = [
  { label: 'Web-Mock', value: 'WEB_MOCK' },
  { label: 'Oracle APEX', value: 'APEX' },
  { label: 'Gerätesimulation', value: 'DEVICE_SIM' },
  { label: 'Bilder', value: 'IMAGES' },
  { label: 'Kein Klick-Dummy', value: 'NONE' },
];

export function dummyProfileLabel(profile?: string): string {
  return DUMMY_PROFILE_OPTIONS.find((o) => o.value === profile)?.label || profile || 'Kein Klick-Dummy';
}

export const TEMPLATE_STATUS_OPTIONS: Array<{ label: string; value: ImplementationTemplateStatus }> = [
  { label: 'Entwurf', value: 'DRAFT' },
  { label: 'Freigegeben', value: 'APPROVED' },
];

export function templateStatusLabel(status?: string): string {
  return status === 'APPROVED' ? 'Freigegeben' : 'Entwurf';
}

export function templateStatusSeverity(status?: string): TagSeverity {
  return status === 'APPROVED' ? 'success' : 'warning';
}
