import { TaskStatus, TaskUiPhase } from '../types';

const phaseLabels: Record<Exclude<TaskUiPhase, ''>, Partial<Record<TaskStatus, string>>> = {
  DUMMY: {
    TODO: 'Neu',
    IN_PROGRESS: 'Dummy in Arbeit',
    REVIEW: 'Oberfläche prüfen',
    APPROVED: 'Oberfläche prüfen',
    DONE: 'Erledigt',
    CLOSED: 'Erledigt',
  },
  UMSETZUNG: {
    TODO: 'Dummy freigegeben',
    IN_PROGRESS: 'Anbindung in Arbeit',
    REVIEW: 'Review',
    APPROVED: 'Review',
    DONE: 'Erledigt',
    CLOSED: 'Erledigt',
  },
};

export interface TaskPhaseBadgeMeta {
  label: string;
  severity: 'warning' | 'info';
  icon: string;
}

export const TASK_UI_PHASE_FILTER_OPTIONS: Array<{ label: string; value: TaskUiPhase }> = [
  { label: 'Klick-Dummy', value: 'DUMMY' },
  { label: 'Umsetzung', value: 'UMSETZUNG' },
];

export const TASK_UI_PHASE_FORM_OPTIONS: Array<{ label: string; value: TaskUiPhase }> = [
  { label: 'Ohne Dummy umsetzen', value: '' },
  { label: 'Klick-Dummy zuerst', value: 'DUMMY' },
];

export const TASK_STATUS_OPTIONS: Array<{ label: string; value: TaskStatus }> = [
  { label: 'To Do (Bereit)', value: 'TODO' },
  { label: 'Spezifikation / Schärfung', value: 'REFINEMENT' },
  { label: 'In Bearbeitung', value: 'IN_PROGRESS' },
  { label: 'Freigegeben (Rollout)', value: 'APPROVED' },
  { label: 'Review / Test', value: 'REVIEW' },
  { label: 'Blockiert', value: 'BLOCKED' },
  { label: 'Erledigt', value: 'DONE' },
  { label: 'Geschlossen (in main)', value: 'CLOSED' },
  { label: "Verworfen (Won't Do)", value: 'WONT_DO' },
];

/** Liefert die einheitliche UI-Bezeichnung eines Task-Status ohne Klick-Dummy-Sonderphase. */
export function taskStatusLabel(status: string): string {
  return TASK_STATUS_OPTIONS.find((o) => o.value === status)?.label ?? status;
}

/** Übersetzt einen technischen Task-Status in die sichtbare Bezeichnung der jeweiligen Klick-Dummy-Phase. */
export function taskPhaseStatusLabel(phase: TaskUiPhase | undefined, status: TaskStatus, fallback: string = status, prMerged = false) {
  if (phase === 'DUMMY' && prMerged && (status === 'REVIEW' || status === 'APPROVED')) return 'Beim Kunden';
  return (phase && phaseLabels[phase][status]) || fallback;
}

/** Liefert Metadaten für das sichtbare Phasen-Badge auf Board, Liste und Task-Dialog. */
export function taskPhaseBadge(phase: TaskUiPhase | undefined): TaskPhaseBadgeMeta | null {
  if (phase === 'DUMMY') {
    return { label: 'Klick-Dummy', severity: 'warning', icon: 'pi pi-desktop' };
  }
  if (phase === 'UMSETZUNG') {
    return { label: 'Umsetzung', severity: 'info', icon: 'pi pi-code' };
  }
  return null;
}

/** Passt Status-Dropdown-Optionen für Tasks mit aktiver Klick-Dummy- oder Umsetzungsphase an. */
export function taskPhaseStatusOptions<T extends { label: string; value: TaskStatus }>(
  phase: TaskUiPhase | undefined,
  options: readonly T[],
  prMerged = false,
): Array<{ label: string; value: TaskStatus }> {
  if (!phase) return options.map((o) => ({ label: o.label, value: o.value }));
  return options.map((o) => ({
    value: o.value,
    label: taskPhaseStatusLabel(phase, o.value, o.label, prMerged),
  }));
}
