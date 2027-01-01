/**
 * Zentrale Rollen-Hilfsfunktionen für die Oberfläche (TW-567 / Befund S3).
 * Spiegelt die verbindliche Rollen-Tabelle aus docs/bedienung/rollen.md und backend/config/auth.py.
 */

export type KIKokonRole =
  | 'ADMIN'
  | 'ARCHITECT'
  | 'PRODUCT_OWNER'
  | 'SECURITY'
  | 'OPERATOR'
  | 'DEVELOPER';

export const normalizeRole = (role?: string | null): string => (role || '').trim().toUpperCase();

export const isAdminRole = (role?: string | null): boolean => normalizeRole(role) === 'ADMIN';

export const isPoOrAdminRole = (role?: string | null): boolean => {
  const r = normalizeRole(role);
  return r === 'ADMIN' || r === 'PRODUCT_OWNER';
};

export const isSteeringRole = (role?: string | null): boolean => {
  const r = normalizeRole(role);
  return r === 'ADMIN' || r === 'ARCHITECT' || r === 'PRODUCT_OWNER';
};

export const isOpsCheckRole = (role?: string | null): boolean => {
  const r = normalizeRole(role);
  return r === 'ADMIN' || r === 'ARCHITECT' || r === 'PRODUCT_OWNER' || r === 'OPERATOR';
};

// ADMIN-exklusive Aktionen (Systemeinstellungen, Tokens, Konten, Zugangsdaten/Secrets, Worker-Prüfbefehle)
export const canManageSettings = isAdminRole;
export const canManageTokens = isAdminRole;
export const canManageCredentials = isAdminRole;
export const canClearLogs = isAdminRole;
export const canManageWorkerCommands = isAdminRole;

// ADMIN + PRODUCT_OWNER (Governance: Löschen von Projekten/Threads/Stages/Releases, Deploy, Promote, Merge, Rollback)
export const canDeleteProject = isPoOrAdminRole;
export const canDeleteThread = isPoOrAdminRole;
export const canDeleteStage = isPoOrAdminRole;
export const canDeleteRelease = isPoOrAdminRole;
export const canDeleteConcept = isPoOrAdminRole;
export const canDeployOrPromote = isPoOrAdminRole;
export const canMergeRelease = isPoOrAdminRole;
export const canMergePullRequest = isPoOrAdminRole;
export const canRollback = isPoOrAdminRole;
export const canSwitchMaintenance = isPoOrAdminRole;
export const canManageApexDb = isPoOrAdminRole;

// ADMIN + ARCHITECT + PRODUCT_OWNER (Anwendungskatalog pflegen)
export const canCreateApplication = isSteeringRole;

// Betriebsprüfungen (Verbindung testen, Smoke-Test)
export const canCheckStageConnection = isOpsCheckRole;
