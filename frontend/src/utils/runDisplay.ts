import type { AgentExecutionRun } from '../types';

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

/** Der Lauf endete, weil das Kontingent des Profils erschöpft war. Derselbe Auftrag klappt später. */
export function isQuotaPause(run: Pick<AgentExecutionRun, 'cli_outcome'>): boolean {
  return run.cli_outcome === 'KONTINGENT';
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
  if (run.include_comments === true || run.include_comments === false) {
    facts.push({ label: 'Kommentare', value: run.include_comments ? 'als Prompt-Kontext mitgegeben' : 'nicht mitgegeben' });
  }
  return facts;
}
