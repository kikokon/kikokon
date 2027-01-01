import { NAV_GROUPS, OPTIONAL_NAV_GROUPS, type NavEntry, type NavGroup } from '../components/navigation';
import type { RoleProfile, RoleProfileNavItem } from '../types';
import { appSessionStorage } from './appStorage';

export const ROLE_PROFILE_UPDATED_EVENT = 'kikokon:role-profile-updated';


export const ROLE_START_REDIRECT_STORAGE_KEY = 'tw_role_start_redirected';

/** „/tasks/“ und „/tasks“ sind dieselbe Route (abschließender „/“ wird ignoriert, außer bei „/“). */
export function normalizeRoute(route: string): string {
  const trimmed = (route ?? '').trim();
  if (!trimmed) return '';
  return trimmed.replace(/\/+$/, '') || '/';
}

/** Ausgeblendete Route; „/settings“ gilt auch für die Unterseiten der Einstellungen. */
const isHidden = (hidden: Set<string>, route: string): boolean => {
  const path = normalizeRoute(route);
  return hidden.has(path) || (hidden.has('/settings') && path.startsWith('/settings/'));
};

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
    items: group.items.filter((item) => !isHidden(hidden, item.to)),
  }));

  for (const extra of profile.extra_nav ?? []) {
    if (!extra?.to || isHidden(hidden, extra.to)) {
      continue;
    }

    const entry: NavEntry = extra.badge
      ? { to: extra.to, label: extra.label, icon: extra.icon, badge: extra.badge }
      : { to: extra.to, label: extra.label, icon: extra.icon };

    // Steht die Seite schon im Menü (egal in welcher Gruppe), keinen zweiten Eintrag anlegen
    if (result.some((group) => group.items.some((item) => normalizeRoute(item.to) === normalizeRoute(entry.to)))) {
      continue;
    }

    const targetHeading = extra.group?.trim() || 'WEITERE';
    const existingGroup = result.find((group) => group.heading === targetHeading);
    if (existingGroup) {
      existingGroup.items.push(entry);
    } else {
      result.push({ heading: targetHeading, items: [entry] });
    }
  }

  return result.filter((group) => group.items.length > 0);
}

/**
 * Menü einer Rolle. Admin-Punkte fallen vor dem Anwenden des Profils weg, damit ein gleichnamiger
 * Zusatzpunkt aus extra_nav (z. B. „Anwendungen“ bei OPERATOR und SECURITY) erhalten bleibt.
 * Seiten, die nur ADMIN öffnen darf, kann auch ein Zusatzpunkt nicht einblenden.
 */
export function navGroupsForRole(groups: NavGroup[], profile: RoleProfile | null, isAdmin: boolean): NavGroup[] {
  if (isAdmin) return applyRoleProfile(groups, profile);

  const locked = new Set(
    groups.flatMap((g) => g.items).filter((item) => item.adminOnly && !item.grantable).map((item) => normalizeRoute(item.to))
  );
  const base = groups.map((group) => ({ ...group, items: group.items.filter((item) => !item.adminOnly) }));
  return applyRoleProfile(
    base,
    profile && {
      ...profile,
      extra_nav: (profile.extra_nav ?? []).filter((extra) => !locked.has(normalizeRoute(extra?.to))),
    }
  );
}

/** Seiten, die im Standardmenü der Rolle fehlen und die sie öffnen darf (Auswahl im Rollenprofil-Dialog). */
export function selectableExtraNav(roleKey: string): RoleProfileNavItem[] {
  const toItems = (groups: NavGroup[], pick: (item: NavEntry) => boolean): RoleProfileNavItem[] =>
    groups.flatMap((group) =>
      group.items.filter(pick).map(({ to, label, icon }) => ({ to, label, icon, group: group.heading }))
    );
  return [
    ...toItems(NAV_GROUPS, (item) => roleKey !== 'ADMIN' && Boolean(item.adminOnly && item.grantable)),
    ...toItems(OPTIONAL_NAV_GROUPS, () => true),
  ];
}

/** Übernimmt die Auswahl aus dem Dialog; nicht angebotene Einträge bleiben samt Reihenfolge erhalten. */
export function mergeExtraNav(
  current: RoleProfileNavItem[],
  offered: RoleProfileNavItem[],
  selected: string[]
): RoleProfileNavItem[] {
  const has = (items: RoleProfileNavItem[], route: string) =>
    items.some((item) => normalizeRoute(item.to) === normalizeRoute(route));
  return [
    ...current.filter((item) => !has(offered, item.to) || selected.includes(normalizeRoute(item.to))),
    ...offered.filter((item) => selected.includes(item.to) && !has(current, item.to)),
  ];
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
  storage: Pick<Storage, 'getItem'> = appSessionStorage
): boolean {
  try {
    return storage.getItem(ROLE_START_REDIRECT_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

export function markStartRouteRedirected(
  storage: Pick<Storage, 'setItem'> = appSessionStorage
): void {
  try {
    storage.setItem(ROLE_START_REDIRECT_STORAGE_KEY, '1');
  } catch {
    // ignore storage errors
  }
}
