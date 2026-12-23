import type { NavEntry, NavGroup } from '../components/navigation';
import type { RoleProfile } from '../types';

export const ROLE_PROFILE_UPDATED_EVENT = 'kikokon:role-profile-updated';


export const ROLE_START_REDIRECT_STORAGE_KEY = 'tw_role_start_redirected';

function getDefaultSessionStorage(): Pick<Storage, 'getItem' | 'setItem'> | undefined {
  try {
    return typeof window !== 'undefined' ? window.sessionStorage : undefined;
  } catch {
    return undefined;
  }
}

/** „/tasks/“ und „/tasks“ sind dieselbe Route (abschließender „/“ wird ignoriert, außer bei „/“). */
export function normalizeRoute(route: string): string {
  const trimmed = (route ?? '').trim();
  if (!trimmed) return '';
  return trimmed.replace(/\/+$/, '') || '/';
}

/**
 * Wendet ein Rollenprofil auf die Navigationsgruppen an.
 * Ohne Profil (null) wird die bestehende Navigation unverändert zurückgegeben.
 */
export function applyRoleProfile(groups: NavGroup[], profile: RoleProfile | null): NavGroup[] {
  if (!profile) {
    return groups;
  }

  const hidden = new Set((profile.hidden_routes ?? []).map(normalizeRoute));
  const result: NavGroup[] = groups.map((group) => ({
    heading: group.heading,
    items: group.items.filter((item) => !hidden.has(normalizeRoute(item.to))),
  }));

  for (const extra of profile.extra_nav ?? []) {
    if (!extra?.to || hidden.has(normalizeRoute(extra.to))) {
      continue;
    }

    const entry: NavEntry = extra.badge
      ? { to: extra.to, label: extra.label, icon: extra.icon, badge: extra.badge }
      : { to: extra.to, label: extra.label, icon: extra.icon };

    const targetHeading = extra.group?.trim() || 'WEITERE';
    const existingGroup = result.find((group) => group.heading === targetHeading);
    if (existingGroup) {
      if (!existingGroup.items.some((item) => item.to === entry.to)) {
        existingGroup.items.push(entry);
      }
    } else {
      result.push({ heading: targetHeading, items: [entry] });
    }
  }

  return result.filter((group) => group.items.length > 0);
}

/**
 * Liefert die Startroute für eine einmalige Weiterleitung von '/', oder null wenn nicht umgeleitet werden soll.
 */
export function startRouteFor(
  profile: RoleProfile | null,
  pathname: string,
  alreadyRedirected: boolean
): string | null {
  if (!profile || alreadyRedirected || pathname !== '/') {
    return null;
  }

  const startRoute = profile.start_route?.trim();
  if (!startRoute || startRoute === '/' || !startRoute.startsWith('/') || startRoute.startsWith('//')) {
    return null;
  }

  return startRoute;
}

export function hasStartRouteRedirected(
  storage: Pick<Storage, 'getItem'> | undefined = getDefaultSessionStorage()
): boolean {
  try {
    return storage?.getItem(ROLE_START_REDIRECT_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

export function markStartRouteRedirected(
  storage: Pick<Storage, 'setItem'> | undefined = getDefaultSessionStorage()
): void {
  try {
    storage?.setItem(ROLE_START_REDIRECT_STORAGE_KEY, '1');
  } catch {
    // ignore storage errors
  }
}
