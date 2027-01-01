import { useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { api } from '../api/client';
import type { Application, Project, TaskReleaseOption } from '../types';
import { projectFilterOptions, releaseFilterOptions } from '../utils/taskFilterOptions';
import { appLocalStorage } from '../utils/appStorage';

const STORAGE_KEY = 'tw_automation_filters';
const NONE = '__NONE__';
export const allScopes = { project_id: '', application_id: '', release_id: '' };
type Scope = typeof allScopes;

export function savedScope(): Scope {
  try {
    const saved = JSON.parse(appLocalStorage.getItem(STORAGE_KEY) || '{}');
    return {
      project_id: typeof saved.project_id === 'string' ? saved.project_id : '',
      application_id: typeof saved.application_id === 'string' ? saved.application_id : '',
      release_id: typeof saved.release_id === 'string' ? saved.release_id : '',
    };
  } catch {
    return allScopes;
  }
}

export function AutomationScopeFilters({ projects, scope, onChange, showClosed }: {
  projects: Project[];
  scope: Scope;
  onChange: (scope: Scope) => void;
  showClosed: boolean;
}) {
  const [applications, setApplications] = useState<Application[]>([]);
  const [releases, setReleases] = useState<TaskReleaseOption[]>([]);
  useEffect(() => {
    api.getApplications().then(setApplications).catch(() => setApplications([]));
    api.getTaskReleaseOptions().then(setReleases).catch(() => setReleases([]));
  }, []);
  useEffect(() => {
    try {
      appLocalStorage.setItem(STORAGE_KEY, JSON.stringify(scope));
    } catch {
      // Die Auswahl bleibt auch bei gesperrtem Speicher für diese Ansicht erhalten.
    }
  }, [scope]);

  const { project_id, application_id, release_id } = scope;
  const project = projects.find((p) => p.id === project_id);
  const linked = new Set(project?.applications?.map((app) => app.id));
  const apps = project ? applications.filter((app) => linked.has(app.id)) : applications;
  const matchingReleases = releases.filter((release) => {
    if (project_id === NONE && release.project_id) return false;
    if (project && release.project_id !== project.id && !linked.has(release.application_id || '')) return false;
    if (application_id === NONE) return !release.application_id;
    return !application_id || release.application_id === application_id;
  });
  const [all, ...options] = releaseFilterOptions(matchingReleases, showClosed, release_id);

  return (
    <>
      <Dropdown value={project_id} options={[
        { label: 'Alle Projekte', value: '' }, { label: 'Ohne Projekt', value: NONE },
        ...projectFilterOptions(projects),
      ]} optionValue="value" optionLabel="label" filter aria-label="Projekt"
        onChange={(e) => onChange({ ...allScopes, project_id: e.value })} className="w-full md:w-14rem" />
      <Dropdown value={application_id} options={[
        { label: 'Alle Anwendungen', value: '' }, { label: 'Ohne Anwendung', value: NONE },
        ...apps.map((app) => ({ label: app.name, value: app.id })),
      ]} optionValue="value" optionLabel="label" filter aria-label="Anwendung"
        onChange={(e) => onChange({ ...scope, application_id: e.value, release_id: '' })} className="w-full md:w-14rem" />
      <Dropdown value={release_id} options={[
        { ...all, value: '' }, { label: 'Ohne Release', value: NONE }, ...options,
      ]} optionValue="value" optionLabel="label" filter aria-label="Release filtern"
        onChange={(e) => onChange({ ...scope, release_id: e.value })} className="w-full md:w-16rem" />
      <Button type="button" size="small" text label="Filter zurücksetzen" icon="pi pi-filter-slash"
        onClick={() => onChange(allScopes)} />
    </>
  );
}
