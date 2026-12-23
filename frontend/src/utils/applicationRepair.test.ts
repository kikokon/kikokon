import { describe, expect, it } from 'vitest';
import { buildRepairTask, repairBlockReason } from './applicationRepair';

const app = { id: 'a1', name: 'Tennis-Bespannung' };

describe('buildRepairTask', () => {
  it('legt einen Bugfix-Task an der Anwendung ohne Projekt an', () => {
    expect(buildRepairTask(app, { title: ' Login-Fehler ', description: ' 500 beim Login ' })).toEqual({
      title: '[Tennis-Bespannung] Login-Fehler',
      description: '500 beim Login',
      application_id: 'a1',
      project_id: null,
      category: 'BUGFIX',
      required_skill: 'systematic-debugging',
      status: 'TODO',
      priority: 'MEDIUM',
    });
  });

  it('setzt das Präfix nicht doppelt', () => {
    expect(buildRepairTask(app, { title: '[Tennis-Bespannung] X', description: '' }).title).toBe('[Tennis-Bespannung] X');
  });
});

describe('repairBlockReason', () => {
  it('warnt ohne Repo-Pfad', () => {
    expect(repairBlockReason({ repo_path: '' })).toContain('Repo-Pfad');
    expect(repairBlockReason({ repo_path: '/home/runner/repos/tb' })).toBeNull();
  });
});
