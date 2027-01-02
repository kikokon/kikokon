import React from 'react';
import { Dialog } from 'primereact/dialog';
import { Tag } from 'primereact/tag';
import type { ProjectRelease, ReleaseStageDeployment, ReleaseTaskSummary } from '../types';
import { ReleaseHistoryArtifacts } from './ReleaseHistoryArtifacts';

interface Props {
  /** null = geschlossen. */
  release: ProjectRelease | null;
  onHide: () => void;
  actions?: React.ReactNode;
  /** TW-418: Projekt bzw. Anwendung; damit lassen sich Bericht bearbeiten und Artefakte per KI erzeugen. */
  projectId?: string;
  applicationId?: string;
  onReleaseUpdated?: (release: ProjectRelease) => void;
}

const KIND_LABEL: Record<string, string> = {
  FEATURE: 'Feature-Release',
  PATCH: 'Patch-Release',
  HOTFIX: 'Hotfix',
};

const STATUS_LABEL: Record<string, string> = {
  PLANNED: 'Geplant',
  READY: 'Bereit für Release',
  DEPLOYED_TEST: 'Auf Test deployed',
  DEPLOYED_PROD: 'Auf Prod deployed',
};

const BACKMERGE_LABEL: Record<string, string> = {
  OPEN: 'offen',
  MERGED: 'gemergt',
  ERROR: 'Fehler',
};

const formatDateTime = (value?: string | null): string => {
  if (!value) return '–';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString('de-DE');
};

const formatDate = (value?: string | null): string => {
  if (!value) return '–';
  const d = new Date(`${value}T00:00:00`);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleDateString('de-DE');
};

const shortSha = (sha?: string): string => (sha ? sha.slice(0, 12) : '');

const taskSeverity = (status: ReleaseTaskSummary['status']): 'success' | 'warning' | 'danger' | 'secondary' => {
  if (status === 'DONE' || status === 'APPROVED' || status === 'CLOSED') return 'success';
  if (status === 'REVIEW') return 'warning';
  if (status === 'BLOCKED') return 'danger';
  return 'secondary';
};

const Field: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <div className="flex flex-column gap-1">
    <span className="text-xs font-semibold text-600">{label}</span>
    <span className="text-sm text-900">{children}</span>
  </div>
);

function StageProof({ dep }: { dep: ReleaseStageDeployment }) {
  const refs = dep.image_refs || {};
  const apexCommit = refs['apex-commit'];
  const apexVersion = refs['apex-app-version'];
  const isApex = Boolean(apexCommit || apexVersion);
  const status = dep.status || 'UNVERIFIED';
  return (
    <li className="flex flex-column gap-1 p-2 border-round border-1 surface-border surface-50" data-testid="history-stage">
      <div className="flex flex-wrap align-items-center gap-2">
        <span className="font-semibold text-sm">{dep.stage_name}</span>
        {status === 'CONFIRMED' ? (
          <Tag value="bestätigt" severity="success" icon="pi pi-check" className="text-xs" />
        ) : status === 'PENDING' ? (
          <Tag value="Nachweis ausstehend" severity="info" icon="pi pi-clock" className="text-xs" />
        ) : (
          <Tag value="⚠ ohne Nachweis" severity="warning" className="text-xs" />
        )}
        <span className="text-xs text-600">{formatDateTime(dep.deployed_at)}</span>
      </div>
      {isApex ? (
        <span className="text-xs text-700">
          APEX: Commit <code className="font-mono">{shortSha(apexCommit) || '–'}</code> · zurückgelesene
          App-Version <code className="font-mono">{apexVersion || '–'}</code>
        </span>
      ) : (
        dep.deployed_image && (
          <span className="text-xs text-700 font-mono" style={{ wordBreak: 'break-all' }}>
            {dep.deployed_image}
          </span>
        )
      )}
      {dep.worker_update?.message && <span className="text-xs text-700">{dep.worker_update.message}</span>}
    </li>
  );
}

/**
 * Detailansicht eines Release aus der Historie (TW-193).
 * Der Releaseplan kann Aktionen zur Metadatenpflege einblenden.
 */
export function ReleaseHistoryDetailDialog({ release, onHide, actions, projectId, applicationId, onReleaseUpdated }: Props) {
  const rollback = release?.rollback || {};
  const backmerge = release?.backmerge || {};
  const hasRollback = Boolean(rollback.at);
  const hasBackmerge = Boolean(backmerge.state || backmerge.number);

  return (
    <Dialog
      header={release ? `Release ${release.version} · ${release.title}` : 'Release'}
      visible={release !== null}
      onHide={onHide}
      style={{ width: '90vw', maxWidth: '820px' }}
      modal
      draggable={false}
    >
      {release && (
        <div className="flex flex-column gap-4" aria-label={actions ? "Release-Details" : "Release-Details (nur lesend)"}>
          {actions}
          <section className="grid">
            <div className="col-12 md:col-4"><Field label="Version"><span className="font-mono">{release.version}</span></Field></div>
            <div className="col-12 md:col-4"><Field label="Release-Art">{KIND_LABEL[release.release_kind || 'FEATURE'] || release.release_kind}</Field></div>
            <div className="col-12 md:col-4"><Field label="Ziel-Branch"><span className="font-mono">{release.target_branch || 'main'}</span></Field></div>
            <div className="col-12 md:col-8"><Field label="Titel">{release.title}</Field></div>
            <div className="col-12 md:col-4"><Field label="Status">{STATUS_LABEL[release.status] || release.status}</Field></div>
            <div className="col-12"><Field label="Ziel">{release.goal || '–'}</Field></div>
            <div className="col-12">
              <Field label="Rahmenbedingungen">
                <span className="white-space-pre-line">{release.constraints || '–'}</span>
              </Field>
            </div>
            <div className="col-12 md:col-4">
              <Field label="Zieldatum">
                {formatDate(release.target_date)}
                {release.target_date && release.target_date_kind === 'SOFT' ? ' (unverbindlich)' : ''}
              </Field>
            </div>
            <div className="col-12 md:col-4"><Field label="Auf Test">{formatDateTime(release.deployed_test_at)}</Field></div>
            <div className="col-12 md:col-4"><Field label="Auf Prod">{formatDateTime(release.deployed_prod_at)}</Field></div>
            <div className="col-12 md:col-6">
              <Field label="Prod-Commit">
                <code className="font-mono" title={release.prod_commit_sha || ''}>{shortSha(release.prod_commit_sha) || '–'}</code>
              </Field>
            </div>
            {release.git_tag && (
              <div className="col-12 md:col-6"><Field label="Git-Tag"><span className="font-mono">{release.git_tag}</span></Field></div>
            )}
            {release.unnumbered_promote_by && (
              <div className="col-12 md:col-6"><Field label="Promote ohne Versionsnummer">bestätigt von {release.unnumbered_promote_by}</Field></div>
            )}
          </section>

          <section className="flex flex-column gap-2">
            <span className="font-bold text-sm">
              Tasks ({release.tasks_merged}/{release.tasks_total} gemergt)
            </span>
            {release.tasks.length === 0 ? (
              <span className="text-sm text-500">Keine Tasks zugeordnet.</span>
            ) : (
              <ul className="list-none m-0 p-0 flex flex-column gap-1">
                {release.tasks.map((t) => (
                  <li key={t.id} className="flex flex-wrap align-items-center gap-2 text-sm" data-testid="history-task">
                    <Tag value={t.status} severity={taskSeverity(t.status)} className="text-xs" />
                    {t.task_key ? (
                      <code className="font-mono text-xs text-600" data-testid="history-task-key">{t.task_key}</code>
                    ) : null}
                    <span className="text-800">{t.title}</span>
                    {t.forgejo_pr_number ? (
                      t.forgejo_pr_url ? (
                        <a href={t.forgejo_pr_url} target="_blank" rel="noopener noreferrer" className="tw-touch-target inline-flex align-items-center text-xs">
                          PR #{t.forgejo_pr_number}
                        </a>
                      ) : (
                        <span className="text-xs">PR #{t.forgejo_pr_number}</span>
                      )
                    ) : (
                      <span className="text-xs text-500">kein PR</span>
                    )}
                    {t.forgejo_pr_number ? (
                      <Tag
                        value={t.forgejo_pr_merged ? 'gemergt' : 'nicht gemergt'}
                        severity={t.forgejo_pr_merged ? 'success' : 'warning'}
                        className="text-xs"
                      />
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="flex flex-column gap-2">
            <span className="font-bold text-sm">Stage-Deployments</span>
            {release.stage_deployments.length === 0 ? (
              <span className="text-sm text-500">Keine Stage-Deployments vermerkt.</span>
            ) : (
              <ul className="list-none m-0 p-0 flex flex-column gap-2">
                {release.stage_deployments.map((dep) => (
                  <StageProof key={`${dep.stage_id}-${dep.deployed_at}`} dep={dep} />
                ))}
              </ul>
            )}
          </section>

          <ReleaseHistoryArtifacts release={release} projectId={projectId} applicationId={applicationId}
            onReleaseUpdated={onReleaseUpdated} />

          {(hasRollback || hasBackmerge) && (
            <section className="flex flex-column gap-2">
              <span className="font-bold text-sm">Rücksprung &amp; Rückführung</span>
              {hasRollback && (
                <div className="text-sm text-800" data-testid="history-rollback">
                  Prod wurde am {formatDateTime(rollback.at)} auf dieses Release zurückgeholt
                  {rollback.by ? ` (durch ${rollback.by})` : ''}
                  {rollback.from_commit ? (
                    <>
                      , vorher lief Commit <code className="font-mono">{shortSha(rollback.from_commit)}</code>
                    </>
                  ) : null}
                  .
                </div>
              )}
              {hasBackmerge && (
                <div className="text-sm text-800" data-testid="history-backmerge">
                  Rückführung nach main: {BACKMERGE_LABEL[backmerge.state || ''] || backmerge.state || '–'}
                  {backmerge.number ? (
                    backmerge.url ? (
                      <>
                        {' · '}
                        <a href={backmerge.url} target="_blank" rel="noopener noreferrer">PR #{backmerge.number}</a>
                      </>
                    ) : (
                      ` · PR #${backmerge.number}`
                    )
                  ) : null}
                  {backmerge.message ? <div className="text-xs text-600">{backmerge.message}</div> : null}
                </div>
              )}
            </section>
          )}
        </div>
      )}
    </Dialog>
  );
}
