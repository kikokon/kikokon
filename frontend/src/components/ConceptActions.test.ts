import { describe, expect, it } from 'vitest';
import { canExecuteActions, describeAction, stripActionsBlock } from './ConceptWorkspace';

describe('Lage-Thread Aktionen', () => {
  it('blendet den Aktionsblock im Text aus', () => {
    const text = 'Lage ist gut.\n\n```aktionen\n[{"type":"sync","task":"TW-1"}]\n```';
    expect(stripActionsBlock(text)).toBe('Lage ist gut.');
  });

  it('beschreibt Aktionen verständlich', () => {
    expect(describeAction({ type: 'set_status', task: 'TW-7', status: 'CLOSED' })).toBe('TW-7: Status auf „Geschlossen“ setzen');
    expect(describeAction({ type: 'publish', task: 'TW-8' })).toContain('Pull-Request');
    expect(describeAction({ type: 'create_task', title: 'Doku' })).toBe('Neuen Task anlegen: „Doku“');
  });

  it('erlaubt das Ausführen nur konfigurierten Rollen, Admin immer (auch bei leerer Liste)', () => {
    expect(canExecuteActions('PRODUCT_OWNER')).toBe(true);
    expect(canExecuteActions('architect')).toBe(true);
    expect(canExecuteActions('ADMIN')).toBe(true);
    expect(canExecuteActions('DEVELOPER')).toBe(false);
    expect(canExecuteActions('OPERATOR')).toBe(false);
    expect(canExecuteActions(undefined)).toBe(false);

    // Konfigurierte Rollenliste & Aussperrschutz für ADMIN
    expect(canExecuteActions('admin', [])).toBe(true);
    expect(canExecuteActions('PRODUCT_OWNER', [])).toBe(false);
    expect(canExecuteActions('DEVELOPER', ['developer'])).toBe(true);
    expect(canExecuteActions('ARCHITECT', ['PRODUCT_OWNER'])).toBe(false);
  });
});
