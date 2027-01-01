import { describe, expect, it, vi } from 'vitest';
import { MAP_EDGE_LIMIT, buildApplicationMap, nodeMetaForApplications } from './applicationMap';

const app = (id: string, name: string, criticality = 'MEDIUM') => ({
  id,
  name,
  criticality: criticality as 'MEDIUM',
  service_type: 'APPLICATION' as never,
  lifecycle_status: 'IN_OPERATION' as never,
});
const dep = (source_id: string, target_id: string, kind = 'USES', status = 'CONFIRMED', embedded_version = '') =>
  ({ source_id, target_id, kind, status, embedded_version }) as never;

const APPS = [app('shop', 'Shop', 'CRITICAL'), app('idp', 'Keycloak [IdP]', 'HIGH'), app('pi', 'Raspberry Pi'), app('wiki', 'Wiki', 'LOW'), app('lager', 'Lager')];
const DEPS = [
  dep('shop', 'idp', 'AUTHENTICATES_VIA'),
  dep('idp', 'pi', 'RUNS_ON'),
  dep('lager', 'shop', 'EMBEDS', 'CONFIRMED', '2.1'),
  dep('wiki', 'pi', 'RUNS_ON', 'PROPOSED'),
  dep('shop', 'pi', 'USES', 'REJECTED'),
  dep('shop', 'weg', 'USES'),
];

describe('buildApplicationMap', () => {
  it('draws confirmed dependencies, leaves out rejected ones and unconnected applications', () => {
    const map = buildApplicationMap(APPS, DEPS);
    expect(map.code.split('\n')).toEqual([
      'flowchart LR',
      '  APP1["Keycloak IdP"]',
      '  APP2["Lager"]',
      '  APP3["Raspberry Pi"]',
      '  APP4["Shop"]',
      '  APP4 -- "authentifiziert über" --> APP1',
      '  APP1 -- "läuft auf" --> APP3',
      '  APP2 -- "bindet Modul ein 2.1" --> APP4',
    ]);
    expect([map.applicationCount, map.dependencyCount, map.tooLarge]).toEqual([4, 3, false]);
    expect(map.nodeIds.wiki).toBeUndefined();
  });

  it('shows proposals dashed and unconnected applications on request', () => {
    const map = buildApplicationMap([...APPS, app('solo', 'Allein')], DEPS, { includeProposed: true, includeUnconnected: true });
    expect(map.code).toContain('-. "läuft auf ?" .->');
    expect(map.applicationCount).toBe(6);
    expect(map.code).toContain('["Allein"]');
  });

  it('focus keeps what the application needs and what depends on it, nothing else', () => {
    const map = buildApplicationMap(APPS, [...DEPS, dep('wiki', 'pi', 'RUNS_ON')], { focusId: 'shop' });
    expect(Object.keys(map.nodeIds).sort()).toEqual(['idp', 'lager', 'pi', 'shop']);
    expect(map.dependencyCount).toBe(3);
    const alone = buildApplicationMap(APPS, DEPS, { focusId: 'wiki' });
    expect([alone.applicationCount, alone.dependencyCount]).toEqual([1, 0]);
  });

  it('survives cycles and flags maps that are too large to read', () => {
    const cyc = buildApplicationMap(APPS, [dep('shop', 'idp'), dep('idp', 'shop')], { focusId: 'shop' });
    expect(cyc.applicationCount).toBe(2);
    const many = Array.from({ length: MAP_EDGE_LIMIT + 2 }, (_, i) => app(`a${i}`, `Dienst ${i}`));
    const chain = many.slice(1).map((a, i) => dep(many[i].id, a.id));
    expect(buildApplicationMap(many, chain).tooLarge).toBe(true);
  });

  it('colours nodes by criticality, marks the focus and opens the application on click', () => {
    const onOpen = vi.fn();
    const map = buildApplicationMap(APPS, DEPS, { focusId: 'shop' });
    const meta = nodeMetaForApplications(map, APPS, { focusId: 'shop', onOpen });
    const shop = meta[map.nodeIds.shop];
    expect(shop).toMatchObject({ stroke: '#b91c1c', strokeWidth: 4 });
    expect(shop.title).toContain('Shop – ');
    expect(meta[map.nodeIds.pi].strokeWidth).toBe(2);
    shop.onClick?.();
    expect(onOpen).toHaveBeenCalledWith('shop');
    expect(Object.keys(meta)).toHaveLength(4);
  });
});
