import type { Task } from '../types';

export interface AiImplementState {
  canStart: boolean;
  /** true, wenn es bereits einen abgeschlossenen KI-Lauf gab – erneuter Start bessert nach. */
  isFollowUp: boolean;
  label: string;
  icon: string;
  tooltip: string;
}

type AiTaskFields = Pick<Task, 'status' | 'is_paused' | 'is_for_developer' | 'has_active_ai_run' | 'has_ai_result'>;

const START_LABEL = 'KI-Umsetzung starten';
const FOLLOW_UP_LABEL = 'KI-Nachbesserung';

/**
 * Zustand des KI-Knopfs in Aufgabenliste & Task-Dialog.
 * Gab es schon einen abgeschlossenen KI-Lauf, heißt der Knopf „KI-Nachbesserung“:
 * ein erneuter Start arbeitet auf dem vorhandenen Task-Branch weiter und verwirft nichts.
 */
export function getAiImplementState(t: AiTaskFields): AiImplementState {
  const isFollowUp = Boolean(t.has_ai_result);
  const label = isFollowUp ? FOLLOW_UP_LABEL : START_LABEL;
  const icon = isFollowUp ? 'pi pi-wrench' : 'pi pi-sparkles';
  const blocked = (tooltip: string): AiImplementState => ({ canStart: false, isFollowUp, label, icon, tooltip });

  if (t.is_paused) {
    return blocked('Task pausiert (Not-Aus) – KI-Umsetzung gesperrt');
  }
  if (t.is_for_developer) {
    return blocked('Für Entwickler reserviert (Human Challenge)');
  }
  if (t.has_active_ai_run) {
    return blocked('KI-Umsetzung läuft bereits im Hintergrund');
  }
  if (t.status === 'TODO' || t.status === 'REFINEMENT') {
    return blocked('KI-Umsetzung erst im Status „In Bearbeitung“ verfügbar (zuerst schärfen & starten)');
  }
  if (t.status !== 'IN_PROGRESS') {
    return blocked('Umsetzung bereits abgeschlossen – nur im Status „In Bearbeitung“ startbar');
  }
  if (isFollowUp) {
    return {
      canStart: true,
      isFollowUp,
      label,
      icon,
      tooltip:
        'KI-Nachbesserung: Es gibt bereits KI-Code auf dem Task-Branch. Ein erneuter Start arbeitet darauf weiter (nichts wird verworfen). Fertig? → im Dialog „Freigeben (Pull-Request)“.',
    };
  }
  return { canStart: true, isFollowUp, label, icon, tooltip: START_LABEL };
}

/**
 * Sperrgrund für den Start-Knopf im KI-Dialog (TW-129), null = Start möglich.
 * Der Dialog läuft, also gibt es dort keinen „läuft bereits“-Fall. Ein lesender Schärfungslauf
 * (ohne Worktree) darf in jedem Status starten; ohne bekannten Status entscheidet der Server.
 */
export function getAiDialogStartBlock(
  task: Pick<Task, 'status' | 'is_paused' | 'is_for_developer'> | null,
  readOnlyRefinementRun: boolean,
): string | null {
  if (!task || readOnlyRefinementRun) return null;
  const state = getAiImplementState({ ...task, has_active_ai_run: false, has_ai_result: false });
  return state.canStart ? null : state.tooltip;
}

export const AI_DONE_LABEL = 'KI fertig – wartet auf Freigabe';
export const AI_DONE_HINT =
  'Die KI-Umsetzung ist abgeschlossen, der Code liegt auf dem Task-Zweig. Der Status bleibt „In Arbeit“, bis Sie im Dialog „Mit KI umsetzen“ freigeben (Pull-Request) oder nachbessern lassen.';

/**
 * TW-105: Die KI-Umsetzung ist fertig, der Mensch ist am Zug. Der Status bleibt „In Arbeit“
 * (die Kette In Arbeit → Freigeben → PR mergen → Review bleibt unverändert); das Board zeigt es nur deutlich.
 */
export function isAiDoneAwaitingRelease(t: Pick<Task, 'status' | 'has_active_ai_run' | 'has_ai_result'>): boolean {
  return t.status === 'IN_PROGRESS' && Boolean(t.has_ai_result) && !t.has_active_ai_run;
}

export interface TaskDialogAiButton {
  disabled: boolean;
  label: string;
  icon: string;
  tooltip: string;
  /** Sichtbarer Hinweis unter dem Knopf, wenn die KI-Umsetzung (noch) gesperrt ist. */
  hint: string | null;
}

/**
 * KI-Knopf im Task-Dialog (TW-115): Start nur im Status „In Bearbeitung“.
 * Im Review öffnet derselbe Knopf den geschützten Worktree samt Test-Preview (kein neuer Start).
 * Not-Aus und Human Challenge blendet der Dialog den Knopf ohnehin aus.
 */
export function getTaskDialogAiButton(t: AiTaskFields): TaskDialogAiButton {
  if (t.has_active_ai_run) {
    const tooltip = 'KI-Umsetzung läuft bereits im Hintergrund';
    return { disabled: true, label: 'KI-Umsetzung läuft…', icon: 'pi pi-spin pi-spinner', tooltip, hint: null };
  }
  if (t.status === 'REVIEW') {
    return {
      disabled: false,
      label: 'Worktree & Test-Preview',
      icon: 'pi pi-desktop',
      tooltip: 'Geschützten Worktree prüfen, auf der Test-Stage (:3090) testen und freigeben',
      hint: null,
    };
  }
  if (t.status === 'APPROVED') {
    // Freigegeben = PR liegt auf Forgejo: hier wird gemergt bzw. mit main abgeglichen (kein neuer KI-Start)
    return {
      disabled: false,
      label: 'Pull-Request & Worktree',
      icon: 'pi pi-code-branch',
      tooltip: 'Pull-Request prüfen und mergen, bei Bedarf mit main abgleichen',
      hint: null,
    };
  }
  if (t.status === 'DONE' || t.status === 'CLOSED' || t.status === 'WONT_DO') {
    // Der Dialog sperrt den Start in diesem Status, bietet aber „Verwerfen“ für einen übrigen Worktree an.
    return {
      disabled: false,
      label: 'Worktree aufräumen',
      icon: 'pi pi-trash',
      tooltip: 'Übrig gebliebenen Worktree ansehen und bei Bedarf verwerfen',
      hint: null,
    };
  }
  const s = getAiImplementState(t);
  return {
    disabled: !s.canStart,
    label: s.label,
    icon: s.icon,
    tooltip: s.tooltip,
    hint: s.canStart ? null : s.tooltip,
  };
}

export interface WorktreeCodeInfo {
  exists?: boolean;
  has_changes?: boolean;
  branch?: string;
  changed_files?: string[];
}

/**
 * Hinweis für den KI-Dialog, wenn im geschützten Worktree bereits Code liegt (Live-Status vom Worker).
 * Liefert null, wenn noch kein KI-Code existiert.
 */
export function describeExistingAiCode(wt: WorktreeCodeInfo | null | undefined): string | null {
  if (!wt?.exists || !wt.has_changes) {
    return null;
  }
  const count = wt.changed_files?.length ?? 0;
  const branch = wt.branch || 'dem Task-Branch';
  const files = count === 0 ? '' : count === 1 ? ' (1 Datei geändert)' : ` (${count} Dateien geändert)`;
  return `Es gibt bereits KI-Code auf ${branch}${files}. Ein erneuter Start ergänzt bzw. überarbeitet diesen Code – er wird nicht verworfen.`;
}

/**
 * „Ergebnis als Snippet speichern“ ist nur ohne geschützten Worktree sinnvoll: Dann liefert die KI
 * ihr Ergebnis nur als Text. Mit Worktree liegt der Code im Task-Branch (→ „Freigeben“) und die
 * Zusammenfassung steht bereits im Ausführungsprotokoll.
 */
export function shouldOfferSnippetSave(opts: {
  hasResult: boolean;
  worktreeMode: boolean;
  worktreeExists?: boolean;
}): boolean {
  return opts.hasResult && !opts.worktreeMode && !opts.worktreeExists;
}

export type AiStopKind = 'NEEDS_REDESIGN' | 'ALREADY_DONE';

export interface AiStopOutcome {
  kind: AiStopKind;
  reason: string;
}

const STOP_DEFAULT_REASON: Record<AiStopKind, string> = {
  NEEDS_REDESIGN: 'Die Task-Beschreibung passt nicht mehr zum aktuellen Code.',
  ALREADY_DONE: 'Die Anforderung ist im aktuellen Code bereits umgesetzt.',
};

/**
 * Hat die KI ohne Änderung gestoppt? Das Backend stellt dann „NEEDS_REDESIGN:“ (Beschreibung
 * veraltet → Schärfung) bzw. „ALREADY_DONE:“ (gibt es schon → Prüfung/Duplikat) samt Begründung
 * an den Anfang der Zusammenfassung.
 */
export function parseAiStop(summary: string | null | undefined): AiStopOutcome | null {
  const text = (summary ?? '').trimStart();
  for (const kind of ['NEEDS_REDESIGN', 'ALREADY_DONE'] as AiStopKind[]) {
    const marker = `${kind}:`;
    if (text.startsWith(marker)) {
      const reason = text.slice(marker.length).split('\n\n---\n\n')[0].trim();
      return { kind, reason: reason || STOP_DEFAULT_REASON[kind] };
    }
  }
  return null;
}

/** Hinweistext für den KI-Dialog. */
export function describeAiStop(stop: AiStopOutcome): { title: string; text: string } {
  if (stop.kind === 'ALREADY_DONE') {
    return {
      title: 'Gibt es schon',
      text: `Die KI hat nichts geändert, weil die Anforderung bereits umgesetzt ist. Der Task steht jetzt auf „Review“ – bitte prüfen und ggf. als Duplikat schließen. ${stop.reason}`,
    };
  }
  return {
    title: 'Neu schärfen nötig',
    text: `Die KI hat nichts geändert, weil die Beschreibung nicht mehr zum aktuellen Code passt. Der Task ist zurück in „Schärfung“, die Rückfrage steht im Posteingang. ${stop.reason}`,
  };
}

/**
 * Hat die KI-Umsetzung Folgetasks angelegt? Das Backend hängt dann einen Schritt
 * „FOLLOWUPS“ an den Lauf (Titel „N Folgetask(s) angelegt“, Detail = Liste).
 */
export function findFollowupStep(
  steps: ReadonlyArray<{ title?: string; detail?: string; type?: string; step_type?: string }> | null | undefined
): { title: string; detail: string } | null {
  const step = [...(steps ?? [])].reverse().find((s) => (s.type ?? s.step_type) === 'FOLLOWUPS');
  return step ? { title: step.title ?? 'Folgetasks angelegt', detail: step.detail ?? '' } : null;
}
