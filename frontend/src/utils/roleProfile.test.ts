import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { NAV_GROUPS } from '../components/navigation';
import type { RoleProfile } from '../types';
import {
  ROLE_START_REDIRECT_STORAGE_KEY,
  applyRoleProfile,
  normalizeRoute,
  hasStartRouteRedirected,
  markStartRouteRedirected,
  startRouteFor,
} from './roleProfile';

const devProfile: RoleProfile = {
  key: 'DEVELOPER',
  label: 'Entwickler',
  start_route: '/',
  hidden_routes: [],
  extra_nav: [],
  dashboard_tiles: [],
  thread_templates: [],
  updated_at: '2026-12-01T10:00:00Z',
};

const opsProfile: RoleProfile = {
  key: 'OPERATOR',
  label: 'Infrastruktur/Betrieb',
  start_route: '/applications',
  hidden_routes: [],
  extra_nav: [],
  dashboard_tiles: [],
  thread_templates: [],
  updated_at: '2026-12-01T10:00:00Z',
};

describe('applyRoleProfile', () => {
  it('lässt die Navigation ohne Profil unverändert', () => {
    expect(applyRoleProfile(NAV_GROUPS, null)).toEqual(NAV_GROUPS);
  });

  it('lässt die Navigation mit dem Standard-Entwicklerprofil in unveränderter Reihenfolge', () => {
    const result = applyRoleProfile(NAV_GROUPS, devProfile);
    expect(result).toEqual(NAV_GROUPS);
    expect(result.map((g) => g.heading)).toEqual(NAV_GROUPS.map((g) => g.heading));
  });

  it('blendet Routen aus hidden_routes aus und hängt extra_nav an bestehende Gruppe an', () => {
    const beforeSnapshot = structuredClone(NAV_GROUPS);
    const out = applyRoleProfile(NAV_GROUPS, {
      ...opsProfile,
      hidden_routes: ['/specs', '/pulse'],
      extra_nav: [
        {
          to: '/applications',
          label: 'Anwendungen',
          icon: 'pi pi-sitemap',
          group: 'WISSEN & QUALITÄT',
        },
      ],
    });

    const routes = out.flatMap((g) => g.items.map((i) => i.to));
    expect(routes).not.toContain('/specs');
    expect(routes).not.toContain('/pulse');
    expect(routes).toContain('/applications');

    const knowledgeGroup = out.find((g) => g.heading === 'WISSEN & QUALITÄT');
    expect(knowledgeGroup?.items.at(-1)).toEqual({
      to: '/applications',
      label: 'Anwendungen',
      icon: 'pi pi-sitemap',
    });

    // Stellt sicher, dass NAV_GROUPS nicht mutiert wurde
    expect(NAV_GROUPS).toEqual(beforeSnapshot);
  });

  it('hängt extra_nav mit unbekannter Gruppe als neue Gruppe ans Ende an', () => {
    const out = applyRoleProfile(NAV_GROUPS, {
      ...opsProfile,
      extra_nav: [
        {
          to: '/applications',
          label: 'Anwendungen',
          icon: 'pi pi-sitemap',
          group: 'INFRASTRUKTUR',
        },
        {
          to: '/servers',
          label: 'Server',
          icon: 'pi pi-server',
          group: 'INFRASTRUKTUR',
        },
      ],
    });

    expect(out.at(-1)).toEqual({
      heading: 'INFRASTRUKTUR',
      items: [
        { to: '/applications', label: 'Anwendungen', icon: 'pi pi-sitemap' },
        { to: '/servers', label: 'Server', icon: 'pi pi-server' },
      ],
    });
  });

  it('blendet Gruppen aus, wenn alle ihre Einträge entfernt wurden', () => {
    const out = applyRoleProfile(NAV_GROUPS, {
      ...opsProfile,
      hidden_routes: ['/'],
    });

    expect(out.find((g) => g.heading === 'START')).toBeUndefined();
    expect(out.map((g) => g.heading)).toEqual(['ARBEIT', 'WISSEN & QUALITÄT', 'BETRIEB']);
  });
});

describe('startRouteFor', () => {
  it('leitet nur einmalig und nur von / um', () => {
    expect(startRouteFor({ ...opsProfile, start_route: '/applications' }, '/', false)).toBe(
      '/applications'
    );
    expect(startRouteFor({ ...opsProfile, start_route: '/applications' }, '/', true)).toBeNull();
    expect(startRouteFor({ ...opsProfile, start_route: '/applications' }, '/tasks', false)).toBeNull();
    expect(startRouteFor(devProfile, '/', false)).toBeNull();
    expect(startRouteFor(null, '/', false)).toBeNull();
  });

  it('ignoriert ungültige oder externe Startrouten', () => {
    expect(startRouteFor({ ...opsProfile, start_route: '' }, '/', false)).toBeNull();
    expect(startRouteFor({ ...opsProfile, start_route: 'https://example.org' }, '/', false)).toBeNull();
    expect(startRouteFor({ ...opsProfile, start_route: '//evil.example' }, '/', false)).toBeNull();
  });
});

describe('sessionStorage-Helfer für Startseiten-Umleitung', () => {
  it('liest und schreibt den Umleitungsstatus sicher in sessionStorage', () => {
    const store = new Map<string, string>();
    const storage: Pick<Storage, 'getItem' | 'setItem'> = {
      getItem: (key) => store.get(key) ?? null,
      setItem: (key, value) => {
        store.set(key, value);
      },
    };

    expect(hasStartRouteRedirected(storage)).toBe(false);
    markStartRouteRedirected(storage);
    expect(store.get(ROLE_START_REDIRECT_STORAGE_KEY)).toBe('1');
    expect(hasStartRouteRedirected(storage)).toBe(true);
  });

  it('fängt Fehler bei blockiertem sessionStorage ab', () => {
    const brokenStorage: Pick<Storage, 'getItem' | 'setItem'> = {
      getItem: vi.fn(() => {
        throw new Error('SecurityError');
      }),
      setItem: vi.fn(() => {
        throw new Error('QuotaExceededError');
      }),
    };

    expect(hasStartRouteRedirected(brokenStorage)).toBe(false);
    expect(() => markStartRouteRedirected(brokenStorage)).not.toThrow();
  });
});

describe('API-Client Methoden für Rollenprofile', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('ruft getRoleProfiles, getRoleProfile und updateRoleProfile mit den erwarteten Endpunkten auf', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => ({
      ok: true,
      json: async () => devProfile,
    }));
    vi.stubGlobal('fetch', fetchMock);

    await api.getRoleProfiles();
    await api.getRoleProfile('OPERATOR');
    await api.updateRoleProfile('OPERATOR', {
      label: 'Infrastruktur/Betrieb',
      start_route: '/applications',
      hidden_routes: ['/pulse'],
      extra_nav: [],
    });

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/v1/settings/role-profiles',
      expect.objectContaining({ headers: expect.any(Object) })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/v1/settings/role-profiles/OPERATOR',
      expect.objectContaining({ headers: expect.any(Object) })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      '/api/v1/settings/role-profiles/OPERATOR',
      expect.objectContaining({
        method: 'PUT',
        body: JSON.stringify({
          label: 'Infrastruktur/Betrieb',
          start_route: '/applications',
          hidden_routes: ['/pulse'],
          extra_nav: [],
        }),
      })
    );
  });
});

describe('normalizeRoute / hidden_routes mit abschließendem „/“', () => {
  it('ignoriert einen abschließenden Schrägstrich, aber nicht bei „/“', () => {
    expect(normalizeRoute('/tasks/')).toBe('/tasks');
    expect(normalizeRoute(' /tasks ')).toBe('/tasks');
    expect(normalizeRoute('/')).toBe('/');
    expect(normalizeRoute('')).toBe('');
  });

  it('blendet „/specs“ auch aus, wenn das Profil „/specs/“ gespeichert hat', () => {
    const out = applyRoleProfile(NAV_GROUPS, { ...devProfile, hidden_routes: ['/specs/'] });
    expect(out.flatMap((g) => g.items.map((i) => i.to))).not.toContain('/specs');
  });
});
