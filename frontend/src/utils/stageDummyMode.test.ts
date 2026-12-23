import { describe, expect, it } from 'vitest';
import {
  formatDummyTaskNumbers,
  isProductionStage,
  parseDummyTaskNumbers,
  resolveStageDummyPayload,
  stageDummyModeBadge,
} from './stageDummyMode';

describe('stageDummyMode', () => {
  it('parst TW-Nummern aus Komma-/Leerzeichen-Listen und dedupliziert positive Zahlen', () => {
    expect(parseDummyTaskNumbers('300, TW-301  tw-300, 0, -5, abc, 42')).toEqual([300, 301, 42]);
    expect(parseDummyTaskNumbers('')).toEqual([]);
  });

  it('formatiert TW-Nummern für das Eingabefeld', () => {
    expect(formatDummyTaskNumbers([300, 301])).toBe('300, 301');
    expect(formatDummyTaskNumbers([])).toBe('');
  });

  it('erkennt Produktions-Stages zuverlässig', () => {
    expect(isProductionStage({ role: 'PROD', stage_type: 'custom' })).toBe(true);
    expect(isProductionStage({ role: 'TEST', stage_type: 'production' })).toBe(true);
    expect(isProductionStage({ role: 'TEST', stage_type: 'staging' })).toBe(false);
  });

  it('erzeugt ein Stage-Badge nur für nicht-produktive Stages mit aktivem Dummy-Modus', () => {
    expect(stageDummyModeBadge({ dummy_mode: 'off', role: 'TEST', stage_type: 'staging' })).toBeNull();
    expect(stageDummyModeBadge({ dummy_mode: 'all', role: 'PROD', stage_type: 'production' })).toBeNull();
    expect(stageDummyModeBadge({ dummy_mode: 'all', role: 'TEST', stage_type: 'staging' })).toEqual({
      label: 'Dummy: Alle Tasks',
      severity: 'warning',
    });
    expect(
      stageDummyModeBadge({
        dummy_mode: 'list',
        dummy_task_numbers: [300, 301],
        role: 'TEST',
        stage_type: 'dev',
      })
    ).toEqual({
      label: 'Dummy: TW-300, TW-301',
      severity: 'warning',
    });
  });

  it('validiert und normalisiert den Stage-Dummy-Payload inkl. Prod-Sperre', () => {
    expect(
      resolveStageDummyPayload({
        stageType: 'production',
        role: 'PROD',
        dummyMode: 'all',
        taskNumbersInput: '300',
      })
    ).toEqual({ ok: true, dummy_mode: 'off', dummy_task_numbers: [] });

    expect(
      resolveStageDummyPayload({
        stageType: 'staging',
        role: 'TEST',
        dummyMode: 'list',
        taskNumbersInput: '',
      })
    ).toEqual({
      ok: false,
      message: 'Bitte mindestens eine positive TW-Nummer für „Ausgewählte Tasks“ eingeben.',
    });

    expect(
      resolveStageDummyPayload({
        stageType: 'staging',
        role: 'TEST',
        dummyMode: 'list',
        taskNumbersInput: 'TW-300, 301',
      })
    ).toEqual({ ok: true, dummy_mode: 'list', dummy_task_numbers: [300, 301] });
  });
});
