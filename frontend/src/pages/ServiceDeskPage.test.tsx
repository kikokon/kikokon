import { describe, expect, it } from 'vitest';
import {
  FALLBACK_ADAPTERS,
  buildSimulatorWebhookPayload,
  buildTaskDeepLinkUrl,
  buildTicketAiProfileOptions,
  getExternalTicketId,
  getTicketStatusMeta,
  ticketAiPayload,
} from './ServiceDeskPage';

describe('ServiceDeskPage helpers', () => {
  it('falls back to the vendor-neutral generic webhook adapter only (TW-508)', () => {
    expect(FALLBACK_ADAPTERS.map((a) => a.id)).toEqual(['generic']);
    expect(FALLBACK_ADAPTERS[0].webhook_path).toBe('/api/v1/servicedesk/webhook/generic');
  });

  it('sends every simulated ticket with external_ticket_id to the general webhook (TW-508)', () => {
    expect(buildSimulatorWebhookPayload('TICKET-1', { title: 'T', description: 'D' })).toEqual({
      external_ticket_id: 'TICKET-1',
      title: 'T',
      description: 'D',
    });
  });

  it('builds a direct task deep-link URL with return breadcrumb to Service Desk', () => {
    const taskId = '11111111-2222-3333-4444-555555555555';
    const url = buildTaskDeepLinkUrl(taskId);
    expect(url).toBe(
      '/tasks?task=11111111-2222-3333-4444-555555555555&returnTo=%2Fservicedesk&returnLabel=Service%20Desk'
    );
  });

  it('maps ticket statuses to German labels and PrimeReact severities', () => {
    expect(getTicketStatusMeta('TASK_CREATED')).toEqual({ label: 'In Entwicklung', severity: 'success' });
    expect(getTicketStatusMeta('RESOLVED')).toEqual({ label: 'Gelöst', severity: 'info' });
    expect(getTicketStatusMeta('IN_ANALYSIS')).toEqual({ label: 'KI-Analyse', severity: 'warning' });
    expect(getTicketStatusMeta('NEW')).toEqual({ label: 'Neu', severity: 'secondary' });
    expect(getTicketStatusMeta('CLOSED')).toEqual({ label: 'Geschlossen', severity: 'secondary' });
  });

  it('offers the default first and only enabled CLI profiles for the ticket analysis (TW-75)', () => {
    const profiles = [
      { id: 'worker-agy', name: 'Google Antigravity CLI', kind: 'CLI', enabled: true },
      { id: 'worker-claude', name: 'Claude Code CLI', kind: 'CLI', enabled: true },
      { id: 'worker-codex', name: 'Codex CLI', kind: 'CLI', enabled: false },
      { id: 'gateway', name: 'LiteLLM', kind: 'GATEWAY', enabled: true },
    ];
    expect(buildTicketAiProfileOptions(profiles, undefined)).toEqual([
      { label: 'Standard (Google Antigravity CLI, bei Fehlschlag Claude)', value: '' },
      { label: 'Google Antigravity CLI', value: 'worker-agy' },
      { label: 'Claude Code CLI', value: 'worker-claude' },
    ]);
    expect(buildTicketAiProfileOptions(profiles, 'worker-claude')[0].label).toBe('Standard aus den Einstellungen (Claude Code CLI)');
    // eine Route auf ein abgeschaltetes Profil gilt nicht: das Backend fällt dann ebenfalls auf das alte Verhalten zurück
    expect(buildTicketAiProfileOptions(profiles, 'worker-codex')[0].label).toBe('Standard (Google Antigravity CLI, bei Fehlschlag Claude)');
    expect(buildTicketAiProfileOptions(undefined, undefined)).toHaveLength(1);
  });

  it('sends the chosen model only when the analysis is switched on (TW-75)', () => {
    expect(ticketAiPayload(true, '')).toEqual({ auto_reproduce_with_ai: true });
    expect(ticketAiPayload(true, 'worker-claude')).toEqual({ auto_reproduce_with_ai: true, ai_profile_id: 'worker-claude' });
    expect(ticketAiPayload(false, 'worker-claude')).toEqual({ auto_reproduce_with_ai: false });
  });

  it('prefers external_ticket_id and falls back to legacy helix_ticket_id (TW-426)', () => {
    expect(getExternalTicketId({ external_ticket_id: 'SUP-42', helix_ticket_id: 'INC-1' })).toBe('SUP-42');
    expect(getExternalTicketId({ helix_ticket_id: 'INC-99' })).toBe('INC-99');
    expect(getExternalTicketId({})).toBe('');
  });
});
