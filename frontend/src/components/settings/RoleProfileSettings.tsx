import { useCallback, useEffect, useMemo, useState } from 'react';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Column } from 'primereact/column';
import { DataTable } from 'primereact/datatable';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { MultiSelect } from 'primereact/multiselect';
import { Tag } from 'primereact/tag';
import { api } from '../../api/client';
import { useNotify } from '../../context/ToastContext';
import type { RoleProfile } from '../../types';
import { ROLE_PROFILE_UPDATED_EVENT, mergeExtraNav, normalizeRoute, selectableExtraNav } from '../../utils/roleProfile';
import { NAV_GROUPS } from '../navigation';
import { SavesDirectly, useSettingsForm } from './settingsForm';

const NAV_ROUTE_ITEMS = NAV_GROUPS.flatMap((group) =>
  group.items.map((item) => ({
    label: `${item.label} (${item.to})`,
    shortLabel: item.label,
    group: group.heading,
    value: item.to,
  }))
);

const NAV_LABEL_BY_ROUTE: Record<string, string> = Object.fromEntries(
  NAV_ROUTE_ITEMS.map((item) => [item.value, item.shortLabel])
);

export function RoleProfileSettings() {
  const { canManage: allowManageSettings } = useSettingsForm();
  const notify = useNotify();
  // Rollenprofile
  const [roleProfiles, setRoleProfiles] = useState<RoleProfile[]>([]);
  const [roleProfilesLoading, setRoleProfilesLoading] = useState(false);
  const [editingProfile, setEditingProfile] = useState<RoleProfile | null>(null);
  const [editLabel, setEditLabel] = useState('');
  const [editStartRoute, setEditStartRoute] = useState('');
  const [editHiddenRoutes, setEditHiddenRoutes] = useState<string[]>([]);
  const [editExtraRoutes, setEditExtraRoutes] = useState<string[]>([]);
  const [savingProfile, setSavingProfile] = useState(false);

  const loadRoleProfiles = useCallback(async () => {
    setRoleProfilesLoading(true);
    try {
      const data = await api.getRoleProfiles();
      setRoleProfiles(data);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Rollenprofile konnten nicht geladen werden.';
      notify.error(msg, 'Rollenprofile');
    } finally {
      setRoleProfilesLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    loadRoleProfiles();
  }, [loadRoleProfiles]);

  const offeredExtraNav = useMemo(() => (editingProfile ? selectableExtraNav(editingProfile.key) : []), [editingProfile]);
  const editedExtraNav = useMemo(
    () => mergeExtraNav(editingProfile?.extra_nav ?? [], offeredExtraNav, editExtraRoutes),
    [editingProfile, offeredExtraNav, editExtraRoutes]
  );
  const keptExtraNav = editedExtraNav.filter(
    (item) => !offeredExtraNav.some((offer) => offer.to === normalizeRoute(item.to))
  );

  const handleExtraRoutesChange = (routes: string[]) => {
    // Neu zugeschaltete Punkte dürfen nicht zugleich ausgeblendet sein, sonst bliebe die Auswahl wirkungslos
    const added = routes.filter((route) => !editExtraRoutes.includes(route));
    setEditExtraRoutes(routes);
    setEditHiddenRoutes((prev) => prev.filter((route) => !added.includes(normalizeRoute(route))));
  };

  const startRouteOptions = useMemo(() => {
    const options = [...NAV_ROUTE_ITEMS.map((item) => ({ label: item.label, value: item.value }))];
    const seen = new Set(options.map((o) => o.value));
    if (editingProfile) {
      for (const extra of editedExtraNav) {
        if (extra.to && !seen.has(extra.to)) {
          seen.add(extra.to);
          options.push({ label: `${extra.label} (${extra.to})`, value: extra.to });
        }
      }
      if (editingProfile.start_route && !seen.has(editingProfile.start_route)) {
        seen.add(editingProfile.start_route);
        options.push({ label: editingProfile.start_route, value: editingProfile.start_route });
      }
    }
    return options;
  }, [editingProfile, editedExtraNav]);

  const openEditProfileDialog = (profile: RoleProfile) => {
    setEditingProfile(profile);
    setEditLabel(profile.label || '');
    setEditStartRoute(profile.start_route || '/');
    setEditHiddenRoutes([...(profile.hidden_routes || [])]);
    const stored = (profile.extra_nav || []).map((item) => normalizeRoute(item.to));
    setEditExtraRoutes(selectableExtraNav(profile.key).map((item) => item.to).filter((to) => stored.includes(to)));
  };

  const closeEditProfileDialog = () => {
    if (savingProfile) return;
    setEditingProfile(null);
    setEditLabel('');
    setEditStartRoute('');
    setEditHiddenRoutes([]);
  };

  const handleSaveRoleProfile = async () => {
    if (!editingProfile || savingProfile) return;
    setSavingProfile(true);
    try {
      const updated = await api.updateRoleProfile(editingProfile.key, {
        label: editLabel,
        start_route: editStartRoute,
        hidden_routes: editHiddenRoutes,
        // Nur bei geänderter Auswahl senden: ohne das Feld lässt das Backend extra_nav unangetastet
        ...(JSON.stringify(editedExtraNav) !== JSON.stringify(editingProfile.extra_nav ?? [])
          ? { extra_nav: editedExtraNav }
          : {}),
      });
      setRoleProfiles((prev) => prev.map((p) => (p.key === updated.key ? updated : p)));
      window.dispatchEvent(new Event(ROLE_PROFILE_UPDATED_EVENT));
      notify.success(`Rollenprofil „${updated.label}“ gespeichert.`, 'Rollenprofile');
      setEditingProfile(null);
      setEditLabel('');
      setEditStartRoute('');
      setEditHiddenRoutes([]);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Rollenprofil konnte nicht gespeichert werden.';
      notify.error(msg, 'Rollenprofil nicht gespeichert');
    } finally {
      setSavingProfile(false);
    }
  };

  const formatRouteLabel = (route: string, profile?: RoleProfile): string => {
    if (NAV_LABEL_BY_ROUTE[route]) {
      return `${NAV_LABEL_BY_ROUTE[route]} (${route})`;
    }
    const extraMatch = profile?.extra_nav?.find((e) => e.to === route);
    if (extraMatch) {
      return `${extraMatch.label} (${route})`;
    }
    return route;
  };

  return (
    <>
      <SavesDirectly />
      <Card
        title="Rollenprofile"
        subTitle="Startseite und sichtbare Menüpunkte je Rolle (Änderungen nur für Administratoren)"
        style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
      >
        <DataTable
          value={roleProfiles}
          dataKey="key"
          loading={roleProfilesLoading}
          emptyMessage="Keine Rollenprofile gefunden."
          size="small"
          stripedRows
          responsiveLayout="scroll"
        >
          <Column
            field="key"
            header="Rolle"
            body={(row: RoleProfile) => <Tag value={row.key} severity="info" />}
            style={{ width: '11rem' }}
          />
          <Column field="label" header="Bezeichnung" style={{ minWidth: '12rem' }} />
          <Column
            field="start_route"
            header="Startseite"
            body={(row: RoleProfile) => <span>{formatRouteLabel(row.start_route, row)}</span>}
            style={{ minWidth: '13rem' }}
          />
          <Column
            field="hidden_routes"
            header="Ausgeblendete Punkte"
            body={(row: RoleProfile) =>
              row.hidden_routes && row.hidden_routes.length > 0 ? (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.35rem' }}>
                  {row.hidden_routes.map((route) => (
                    <Tag key={route} value={NAV_LABEL_BY_ROUTE[route] || route} severity="warning" />
                  ))}
                </div>
              ) : (
                <span style={{ color: 'var(--text-color-secondary)', fontSize: '0.85rem' }}>Keine</span>
              )
            }
          />
          <Column
            header="Aktion"
            body={(row: RoleProfile) =>
              allowManageSettings ? (
                <Button
                  type="button"
                  label="Bearbeiten"
                  icon="pi pi-pencil"
                  size="small"
                  outlined
                  onClick={() => openEditProfileDialog(row)}
                />
              ) : null
            }
            style={{ width: '9rem', textAlign: 'right' }}
          />
        </DataTable>
      </Card>

      <Dialog
        header={editingProfile ? `Rollenprofil bearbeiten: ${editingProfile.key}` : 'Rollenprofil bearbeiten'}
        visible={Boolean(editingProfile)}
        onHide={closeEditProfileDialog}
        style={{ width: '92vw', maxWidth: '540px' }}
        dismissableMask={!savingProfile}
        footer={
          <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'flex-end', gap: '0.5rem' }}>
            <Button
              type="button"
              label="Abbrechen"
              severity="secondary"
              outlined
              className="m-0"
              disabled={savingProfile}
              onClick={closeEditProfileDialog}
            />
            <Button
              type="button"
              label="Speichern"
              icon="pi pi-check"
              className="m-0"
              loading={savingProfile}
              onClick={handleSaveRoleProfile}
            />
          </div>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          <div>
            <label htmlFor="role_profile_label" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Bezeichnung
            </label>
            <InputText
              id="role_profile_label"
              value={editLabel}
              onChange={(e) => setEditLabel(e.target.value)}
              placeholder="z. B. Infrastruktur/Betrieb"
              style={{ width: '100%' }}
            />
          </div>

          <div>
            <label htmlFor="role_profile_start_route" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Startseite
            </label>
            <Dropdown
              inputId="role_profile_start_route"
              value={editStartRoute}
              options={startRouteOptions}
              onChange={(e) => setEditStartRoute(e.value)}
              placeholder="Startseite wählen"
              style={{ width: '100%' }}
            />
          </div>

          <div>
            <label htmlFor="role_profile_hidden_routes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Ausgeblendete Menüpunkte
            </label>
            <MultiSelect
              inputId="role_profile_hidden_routes"
              value={editHiddenRoutes}
              options={NAV_ROUTE_ITEMS.map((item) => ({ label: item.label, value: item.value }))}
              onChange={(e) => setEditHiddenRoutes(Array.isArray(e.value) ? e.value : [])}
              display="chip"
              filter
              placeholder="Menüpunkte zum Ausblenden wählen..."
              style={{ width: '100%' }}
            />
          </div>

          <div>
            <label htmlFor="role_profile_extra_nav" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Zusätzliche Menüpunkte
            </label>
            <MultiSelect
              inputId="role_profile_extra_nav"
              value={editExtraRoutes}
              options={offeredExtraNav.map((item) => ({ label: `${item.label} (${item.to})`, value: item.to }))}
              onChange={(e) => handleExtraRoutesChange(Array.isArray(e.value) ? e.value : [])}
              display="chip"
              placeholder="Menüpunkte zum Hinzufügen wählen..."
              style={{ width: '100%' }}
            />
            {keptExtraNav.length > 0 && (
              <small style={{ color: 'var(--text-color-secondary)' }}>
                Bleibt außerdem erhalten: {keptExtraNav.map((item) => item.label).join(', ')}
              </small>
            )}
          </div>

          <div style={{ fontSize: '0.8rem', color: 'var(--text-color-secondary)' }}>
            Das Profil steuert nur Menü und Startseite. Welche Rechte jemand hat, legt die Rolle fest.
          </div>
        </div>
      </Dialog>
    </>
  );
}
