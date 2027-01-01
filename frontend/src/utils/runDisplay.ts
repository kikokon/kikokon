import type { AgentExecutionRun } from '../types';
import { formatDateTime } from './dateTime';

type RunLike = Pick<AgentExecutionRun, 'status' | 'created_at'> & Partial<AgentExecutionRun>;

/** Wo ein Lauf gerade steht. Läufe von vor der Einführung der Phase werden über started_at eingeordnet. */
export function runPhase(run: RunLike): 'WARTET' | 'LAEUFT' | '' {
  if (run.status !== 'PENDING') return '';
  if (run.phase === 'WARTET' || run.phase === 'LAEUFT') return run.phase;
  return run.started_at ? 'LAEUFT' : 'WARTET';
}

export function formatDuration(seconds: number): string {
  const secs = Math.max(0, Math.round(seconds));
  if (secs < 60) return `${secs} s`;
  const minutes = Math.floor(secs / 60);
  if (minutes < 60) return `${minutes} Min.`;
  const rest = minutes % 60;
  return rest ? `${Math.floor(minutes / 60)} Std. ${rest} Min.` : `${Math.floor(minutes / 60)} Std.`;
}

/** „Wartet seit 2 Min.“ / „Läuft seit 4 Min.“ – leer bei abgeschlossenen Läufen. */
export function runPhaseLabel(run: RunLike, nowMs: number = Date.now()): string {
  const phase = runPhase(run);
  if (!phase) return '';
  const since = phase === 'LAEUFT' ? run.started_at || run.created_at : run.created_at;
  const duration = formatDuration((nowMs - new Date(since).getTime()) / 1000);
  return phase === 'LAEUFT' ? `Läuft seit ${duration}` : `Wartet seit ${duration}`;
}

const CLI_OUTCOME_LABELS: Record<string, string> = {
  OK: 'sauber beendet',
  ZEITLIMIT: 'Zeitlimit erreicht',
  HING: 'hing, vom Worker beendet',
  FEHLER: 'mit Fehler beendet',
  UNTERBROCHEN: 'unterbrochen',
  ABGEBROCHEN: 'abgebrochen',
  KEINE_SCHREIBRECHTE: 'keine Schreibrechte',
  KONTINGENT: 'Kontingent erschöpft',
  RUECKFRAGE: 'wartet auf Antwort (Rückfrage im Posteingang)',
};

export function cliOutcomeLabel(outcome?: string | null): string {
  if (!outcome) return '';
  return CLI_OUTCOME_LABELS[outcome] || outcome;
}

export function runStatusLabel(status?: string | null): string {
  switch (status) {
    case 'CANCELLED':
      return 'Abgebrochen';
    case 'PENDING':
      return 'Läuft';
    default:
      return status || '';
  }
}

export function runStatusSeverity(
  status?: string | null,
): 'success' | 'warning' | 'danger' | 'info' | 'secondary' {
  switch (status) {
    case 'SUCCESS':
      return 'success';
    case 'WARNING':
      return 'warning';
    case 'FAILED':
      return 'danger';
    case 'CANCELLED':
      return 'secondary';
    default:
      return 'info';
  }
}

/** Der Lauf endete, weil das Kontingent des Profils erschöpft war. Derselbe Auftrag klappt später. */
export function isQuotaPause(run: Pick<AgentExecutionRun, 'cli_outcome'>): boolean {
  return run.cli_outcome === 'KONTINGENT';
}

/** Der Lauf hat sein Zeitlimit erreicht. */
export function isTimeoutRun(run: Pick<AgentExecutionRun, 'cli_outcome'>): boolean {
  return run.cli_outcome === 'ZEITLIMIT';
}

/** Klare Meldung für einen Lauf im Zeitlimit (mit/ohne Worktree-Änderungen). */
export function runTimeoutMessage(run: RunLike): string {
  const firstPara = (run.summary || '')
    .split('\n\n')
    .map((p) => p.trim())
    .find(Boolean);
  const firstLine = firstPara?.split('\n').map((l) => l.trim()).find(Boolean) || '';
  if (firstLine.startsWith('Zeitlimit')) return firstLine;
  if (run.worktree_has_changes === false) {
    return 'Zeitlimit erreicht. Der Lauf hat keine Änderungen im Worktree hinterlassen. Ergebnis prüfen, dann fortsetzen oder das Zeitlimit in den Einstellungen anpassen.';
  }
  return 'Zeitlimit erreicht. Der Stand im Worktree bleibt erhalten. Ergebnis prüfen, dann fortsetzen oder freigeben.';
}

/** Die getrennten Befunde eines abgeschlossenen Laufs: Ausgang der CLI, Worktree, Testnachweis. */
export function runFacts(run: RunLike): { label: string; value: string }[] {
  const facts: { label: string; value: string }[] = [];
  if (run.cli_outcome) {
    const exit = run.cli_exit_code === null || run.cli_exit_code === undefined ? '' : ` (Exit-Code ${run.cli_exit_code})`;
    facts.push({ label: 'CLI', value: cliOutcomeLabel(run.cli_outcome) + exit });
  }
  if (run.worktree_has_changes === true) {
    facts.push({
      label: 'Worktree',
      value: run.changed_files_count ? `${run.changed_files_count} Datei(en) geändert` : 'geändert',
    });
  } else if (run.worktree_has_changes === false) {
    facts.push({ label: 'Worktree', value: 'keine Änderung' });
  }
  if (run.test_evidence) facts.push({ label: 'Tests laut CLI', value: run.test_evidence });
  if (run.test_scope_results && run.test_scope_results.length > 0) {
    for (const scope of run.test_scope_results) {
      const value =
        scope.status === 'not_affected'
          ? 'nicht betroffen'
          : scope.evidence || (scope.status === 'missing' ? 'kein Nachweis' : scope.status);
      facts.push({ label: `Tests: ${scope.label || scope.id}`, value });
    }
  }
  if (run.sandbox_skipped_count) {
    facts.push({
      label: 'In der Sandbox übersprungen',
      value: `${run.sandbox_skipped_count} Test(s) ohne Sockets, offen bis zur CI bzw. zum Prüflauf`,
    });
  }
  if (run.include_comments === true || run.include_comments === false) {
    facts.push({ label: 'Kommentare', value: run.include_comments ? 'als Prompt-Kontext mitgegeben' : 'nicht mitgegeben' });
  }
  if (run.cancelled_by || run.cancelled_at) {
    const parts = [
      run.cancelled_by ? `von ${run.cancelled_by}` : '',
      run.cancelled_at ? `am ${formatDateTime(run.cancelled_at)}` : '',
    ].filter(Boolean);
    facts.push({ label: 'Abgebrochen', value: parts.join(' ') });
  }
  return facts;
}

/** Aktuelle Aktivität eines laufenden Laufs aus dem letzten PROGRESS-Schritt (TW-527). */
export function currentRunActivity(run: RunLike): string {
  if (run.status !== 'PENDING') return '';
  const steps = run.steps ?? [];
  for (let i = steps.length - 1; i >= 0; i -= 1) {
    const step = steps[i];
    const type = (step.step_type || step.type || '').toUpperCase();
    if (type === 'PROGRESS' && step.title?.trim()) {
      return step.title.trim();
    }
  }
  return '';
}
