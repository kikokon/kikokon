import type { DummyMode, ProjectStage, StageRole, StageType } from '../types';

export const DUMMY_MODE_OPTIONS: Array<{ label: string; value: DummyMode }> = [
  { label: 'Aus (Standard)', value: 'off' },
  { label: 'Alle Tasks (auf Test-Stage aktiv)', value: 'all' },
  { label: 'Ausgewählte Tasks (TW-Nummern)', value: 'list' },
];

/** Prüft, ob eine Stage produktiv ist und damit keinen Klick-Dummy-Modus aktivieren darf. */
export function isProductionStage(stage: { role?: StageRole; stage_type?: StageType }): boolean {
  return stage.role === 'PROD' || stage.stage_type === 'production';
}

/** Parst kommagetrennte oder mit „TW-“ versehene Task-Nummern in eindeutige positive Ganzzahlen. */
export function parseDummyTaskNumbers(raw: string): number[] {
  const seen = new Set<number>();
  const result: number[] = [];
  for (const token of raw.split(/[\s,;]+/)) {
    const cleaned = token.trim().replace(/^TW-/i, '');
    if (!/^\d+$/.test(cleaned)) continue;
    const num = Number(cleaned);
    if (!Number.isSafeInteger(num) || num <= 0 || seen.has(num)) continue;
    seen.add(num);
    result.push(num);
  }
  return result;
}

/** Formatiert gespeicherte TW-Nummern als lesbare Eingabezeile. */
export function formatDummyTaskNumbers(numbers?: number[]): string {
  return Array.isArray(numbers) && numbers.length > 0 ? numbers.join(', ') : '';
}

/** Liefert ein kompaktes Stage-Badge für aktive Klick-Dummy-Modi außerhalb von Prod. */
export function stageDummyModeBadge(
  stage: Pick<ProjectStage, 'dummy_mode' | 'dummy_task_numbers' | 'role' | 'stage_type'>,
): { label: string; severity: 'warning' } | null {
  if (isProductionStage(stage) || !stage.dummy_mode || stage.dummy_mode === 'off') {
    return null;
  }
  if (stage.dummy_mode === 'all') {
    return { label: 'Dummy: Alle Tasks', severity: 'warning' };
  }
  const nums = Array.isArray(stage.dummy_task_numbers) ? stage.dummy_task_numbers : [];
  const label = nums.length > 0 ? `Dummy: ${nums.map((n) => `TW-${n}`).join(', ')}` : 'Dummy: Ausgewählte Tasks';
  return { label, severity: 'warning' };
}

/** Validiert und normalisiert `dummy_mode` + `dummy_task_numbers` inkl. Prod-Schutz für Stage-Formulare. */
export function resolveStageDummyPayload(params: {
  stageType?: StageType;
  role?: StageRole;
  dummyMode?: DummyMode;
  taskNumbersInput: string;
}): { ok: true; dummy_mode: DummyMode; dummy_task_numbers: number[] } | { ok: false; message: string } {
  if (isProductionStage({ stage_type: params.stageType, role: params.role })) {
    return { ok: true, dummy_mode: 'off', dummy_task_numbers: [] };
  }
  const mode: DummyMode = params.dummyMode ?? 'off';
  const taskNumbers = mode === 'list' ? parseDummyTaskNumbers(params.taskNumbersInput) : [];
  if (mode === 'list' && taskNumbers.length === 0) {
    return {
      ok: false,
      message: 'Bitte mindestens eine positive TW-Nummer für „Ausgewählte Tasks“ eingeben.',
    };
  }
  return { ok: true, dummy_mode: mode, dummy_task_numbers: taskNumbers };
}
