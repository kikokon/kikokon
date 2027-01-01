import React, { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { TabPanel, TabView } from 'primereact/tabview';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { TaskFlowView } from '../components/TaskFlowView';
import { KIKokonOverview } from '../components/KIKokonOverview';
import { MarkdownViewer } from '../components/MarkdownViewer';
import { ThreadDocsModal } from '../components/ThreadDocsModal';
import { useActiveProject } from '../context/ProjectContext';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import type { Project, ProjectThread, RoleDocPool } from '../types';

const ROLE_OPTIONS = [
  { label: 'Alle Rollen', value: '' },
  { label: 'Solution Architect', value: 'SOLUTION_ARCHITECT' },
  { label: 'Software Architect', value: 'SOFTWARE_ARCHITECT' },
  { label: 'Dev Lead', value: 'DEV_LEAD' },
  { label: 'Lead PO', value: 'LEAD_PO' },
  { label: 'Interface Lead', value: 'INTERFACE_LEAD' },
];

export const DocsTrainingPage: React.FC = () => {
  const { activeProjectId } = useActiveProject();
  const { settings } = useSettings();
  const notify = useNotify();
  const [projects, setProjects] = useState<Project[]>([]);
  const [roleDocs, setRoleDocs] = useState<RoleDocPool[]>([]);
  const [loading, setLoading] = useState(true);

  const [searchQuery, setSearchQuery] = useState('');
  const [docStatusFilter, setDocStatusFilter] = useState<'ALL' | 'READY' | 'MISSING'>('ALL');
  const [selectedRoleFilter, setSelectedRoleFilter] = useState<string>('');
  const [syncingWiki, setSyncingWiki] = useState(false);

  // ThreadDocsModal State
  const [docsTarget, setDocsTarget] = useState<{ projectId: string; thread: ProjectThread } | null>(null);

  // Neuer Rollen-Leitfaden Dialog
  const [createRoleDocOpen, setCreateRoleDocOpen] = useState(false);
  const [newDocRole, setNewDocRole] = useState<string>('SOLUTION_ARCHITECT');
  const [newDocTitle, setNewDocTitle] = useState('');
  const [newDocContent, setNewDocContent] = useState('');
  const [savingRoleDoc, setSavingRoleDoc] = useState(false);

  const loadData = async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const [projList, docsList] = await Promise.all([
        api.getProjects(),
        api.getRoleDocs(selectedRoleFilter || undefined),
      ]);
      setProjects(projList);
      setRoleDocs(docsList);
      setDocsTarget((prev) => {
        if (!prev) return null;
        const updatedProj = projList.find((p) => p.id === prev.projectId);
        const updatedThread = updatedProj?.threads?.find((t) => t.id === prev.thread.id);
        return updatedThread ? { projectId: prev.projectId, thread: updatedThread } : prev;
      });
    } catch (err) {
      console.error('Fehler beim Laden der Doku- & Schulungsdaten', err);
    } finally {
      if (!silent) setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
  }, [selectedRoleFilter]);

  const hasRunningDocJobs = useMemo(
    () => projects.some((p) => (p.threads || []).some((t) => t.docs_generation_status === 'RUNNING')),
    [projects]
  );

  useEffect(() => {
    if (!hasRunningDocJobs) return;
    const timer = setInterval(() => {
      loadData(true);
    }, 5000);
    return () => clearInterval(timer);
  }, [hasRunningDocJobs]);

  const threadRows = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const visibleProjects = activeProjectId ? projects.filter((p) => p.id === activeProjectId) : projects;

    const rows: Array<{ project: Project; thread: ProjectThread }> = [];
    visibleProjects.forEach((project) => {
      (project.threads || []).forEach((thread) => {
        const hasTech = Boolean(thread.documentation_markdown?.trim());
        const hasRunbook = Boolean(thread.runbook_markdown?.trim());
        const hasTraining = Boolean(thread.training_markdown?.trim());
        const isComplete = hasTech && hasRunbook && hasTraining;

        if (docStatusFilter === 'READY' && !isComplete) return;
        if (docStatusFilter === 'MISSING' && isComplete) return;

        if (
          q &&
          !thread.title.toLowerCase().includes(q) &&
          !project.name.toLowerCase().includes(q) &&
          !(thread.objective || '').toLowerCase().includes(q)
        ) {
          return;
        }
        rows.push({ project, thread });
      });
    });
    return rows;
  }, [projects, activeProjectId, searchQuery, docStatusFilter]);

  const syncTargetProject = useMemo(() => {
    if (activeProjectId) {
      return projects.find((p) => p.id === activeProjectId) || null;
    }
    return projects.find((p) => Boolean(p.git_url?.trim())) || projects[0] || null;
  }, [projects, activeProjectId]);

  const handleSyncForgejoWiki = async () => {
    if (!syncTargetProject) return;
    setSyncingWiki(true);
    try {
      const res = await api.syncProjectWithForgejo(syncTargetProject.id);
      const warnText = res.warnings.length > 0 ? ` Hinweise: ${res.warnings.join('; ')}` : '';
      notify.info(`${res.message}${warnText}`, 'Forgejo-Wiki-Sync');
      await loadData();
    } catch (err: any) {
      notify.error(`Forgejo-Wiki-Sync fehlgeschlagen: ${err.message}`);
    } finally {
      setSyncingWiki(false);
    }
  };

  const handleCreateRoleDoc = async () => {
    if (!newDocTitle.trim() || !newDocContent.trim()) return;
    setSavingRoleDoc(true);
    try {
      await api.createRoleDoc({
        role_type: newDocRole as RoleDocPool['role_type'],
        title: newDocTitle.trim(),
        guidelines_markdown: newDocContent.trim(),
        version: '1.0',
        is_global_default: true,
      });
      setCreateRoleDocOpen(false);
      setNewDocTitle('');
      setNewDocContent('');
      await loadData();
    } catch (err: any) {
      notify.error(err?.message || 'Rollen-Leitfaden konnte nicht gespeichert werden.');
    } finally {
      setSavingRoleDoc(false);
    }
  };

  return (
    <div className="p-2 sm:p-4 max-w-7xl mx-auto flex flex-column gap-3">
      {/* Header */}
      <div className="surface-card p-3 sm:p-4 border-round shadow-1 border-1 surface-border flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-3">
        <div>
          <span className="text-purple-600 font-semibold text-xs uppercase tracking-wider">
            WISSEN &amp; QUALITÄT
          </span>
          <h2 className="text-xl sm:text-2xl font-bold text-900 m-0 mt-1">
            Doku &amp; Schulung
          </h2>
          <p className="text-600 m-0 mt-1 text-xs sm:text-sm">
            Technische Dokus (ADR), Betriebshandbücher, Schulungsunterlagen und Rollen-Leitfäden an einem Ort.
          </p>
        </div>
        <div className="flex flex-wrap align-items-center gap-2">
          <Tag
            severity="info"
            value={`Schulungs-Zielgruppe: ${settings.default_training_audience || 'Endanwender & Support'}`}
          />
          <Link
            to="/settings"
            className="p-button p-component p-button-outlined p-button-secondary p-button-sm no-underline"
          >
            <span className="p-button-icon p-button-icon-left pi pi-cog" aria-hidden="true" />
            <span className="p-button-label">Anpassen</span>
          </Link>
          {syncTargetProject?.git_url && (
            <Button
              type="button"
              label={`Mit Forgejo-Wiki synchronisieren (${syncTargetProject.name})`}
              icon="pi pi-sync"
              size="small"
              outlined
              loading={syncingWiki}
              onClick={handleSyncForgejoWiki}
            />
          )}
        </div>
      </div>

      <TabView>
        <TabPanel header={`Thread-Dokus & Schulungsunterlagen (${threadRows.length})`} leftIcon="pi pi-book mr-2">
          <div className="flex flex-wrap justify-content-between align-items-center gap-2 mb-3">
            <IconField iconPosition="left" className="w-full md:w-22rem">
              <InputIcon className="pi pi-search" />
              <InputText
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Thread, Projekt oder Ziel suchen..."
                className="w-full p-inputtext-sm"
              />
            </IconField>

            <Dropdown
              value={docStatusFilter}
              options={[
                { label: 'Alle Threads', value: 'ALL' },
                { label: 'Vollständig (Doku + Runbook + Schulung)', value: 'READY' },
                { label: 'Unvollständig / Fehlt noch', value: 'MISSING' },
              ]}
              onChange={(e) => setDocStatusFilter(e.value)}
              className="p-inputtext-sm"
            />
          </div>

          {loading ? (
            <div className="text-sm text-500 py-4">Lade Feature-Threads...</div>
          ) : threadRows.length === 0 ? (
            <Card className="shadow-1 border-1 surface-border">
              <div className="text-sm text-500 text-center py-4">
                Keine passenden Feature-Threads gefunden.
              </div>
            </Card>
          ) : (
            <div className="flex flex-column gap-2">
              {threadRows.map(({ project, thread }) => {
                const hasTech = Boolean(thread.documentation_markdown?.trim());
                const hasRunbook = Boolean(thread.runbook_markdown?.trim());
                const hasTraining = Boolean(thread.training_markdown?.trim());

                return (
                  <div
                    key={thread.id}
                    className="surface-card p-3 border-round border-1 surface-border flex flex-column md:flex-row md:align-items-center justify-content-between gap-3"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap align-items-center gap-2 mb-1">
                        <Tag value={project.name} severity="secondary" />
                        <Tag value={hasTech ? 'ADR / Doku ✓' : 'ADR fehlt'} severity={hasTech ? 'success' : 'warning'} />
                        <Tag value={hasRunbook ? 'Runbook ✓' : 'Runbook fehlt'} severity={hasRunbook ? 'success' : 'warning'} />
                        <Tag
                          value={hasTraining ? 'Schulung ✓' : 'Schulung fehlt'}
                          severity={hasTraining ? 'success' : 'danger'}
                        />
                        {thread.docs_generation_status === 'RUNNING' && (
                          <Tag value="KI generiert..." icon="pi pi-spin pi-spinner" severity="info" />
                        )}
                        {thread.docs_generation_status === 'FAILED' && (
                          <Tag value="Generierung fehlgeschlagen" severity="danger" />
                        )}
                      </div>
                      <div className="font-bold text-sm text-900">{thread.title}</div>
                      {thread.objective && (
                        <div className="text-xs text-600 mt-1 line-clamp-1">{thread.objective}</div>
                      )}
                    </div>

                    <Button
                      type="button"
                      size="small"
                      icon={hasTech || hasRunbook || hasTraining ? 'pi pi-eye' : 'pi pi-sparkles'}
                      label={hasTech || hasRunbook || hasTraining ? 'Öffnen / Aktualisieren' : 'Mit KI generieren'}
                      outlined={hasTech || hasRunbook || hasTraining}
                      onClick={() => setDocsTarget({ projectId: project.id, thread })}
                    />
                  </div>
                );
              })}
            </div>
          )}
        </TabPanel>

        <TabPanel header={`Rollen-Dokumentations-Pool (${roleDocs.length})`} leftIcon="pi pi-users mr-2">
          <div className="flex flex-wrap justify-content-between align-items-center gap-2 mb-3">
            <Dropdown
              optionValue="value"
              value={selectedRoleFilter}
              options={ROLE_OPTIONS}
              optionLabel="label"
              onChange={(e) => setSelectedRoleFilter(e.value ?? '')}
              className="p-inputtext-sm"
            />
            <Button
              type="button"
              size="small"
              icon="pi pi-plus"
              label="Neuer Rollen-Leitfaden"
              onClick={() => setCreateRoleDocOpen(true)}
            />
          </div>

          {roleDocs.length === 0 ? (
            <Card className="shadow-1 border-1 surface-border">
              <div className="text-sm text-500 text-center py-4">
                Noch keine Einträge im Rollen-Dokumentations-Pool vorhanden.
              </div>
            </Card>
          ) : (
            <div className="grid">
              {roleDocs.map((doc) => (
                <div key={doc.id} className="col-12 md:col-6">
                  <Card className="shadow-1 border-1 surface-border h-full">
                    <div className="flex justify-content-between align-items-center mb-2">
                      <Tag value={doc.role_type} severity="info" />
                      <span className="text-xs text-500">
                        v{doc.version} • {new Date(doc.updated_at).toLocaleDateString('de-AT')}
                      </span>
                    </div>
                    <h4 className="m-0 mb-2 text-base text-900">{doc.title}</h4>
                    <MarkdownViewer content={doc.guidelines_markdown} maxHeight="16rem" />
                  </Card>
                </div>
              ))}
            </div>
          )}
        </TabPanel>
        <TabPanel header="So läuft ein Task" leftIcon="pi pi-map mr-2">
          <Card className="shadow-1 border-1 surface-border mb-3" title="Überblick: So arbeitet KIKokon">
            <KIKokonOverview />
          </Card>
          <Card className="shadow-1 border-1 surface-border" title="So läuft ein Task durch KIKokon">
            <TaskFlowView />
          </Card>
        </TabPanel>
      </TabView>

      {docsTarget && (
        <ThreadDocsModal
          visible={Boolean(docsTarget)}
          onHide={() => setDocsTarget(null)}
          projectId={docsTarget.projectId}
          thread={docsTarget.thread}
          onDocsUpdated={async () => {
            const projList = await api.getProjects();
            setProjects(projList);
            const updatedProj = projList.find((p) => p.id === docsTarget.projectId);
            const updatedThread = updatedProj?.threads?.find((t) => t.id === docsTarget.thread.id);
            if (updatedThread) {
              setDocsTarget({ projectId: docsTarget.projectId, thread: updatedThread });
            }
          }}
        />
      )}

      <Dialog
        header="Neuer Rollen-Leitfaden"
        visible={createRoleDocOpen}
        style={{ width: '90vw', maxWidth: '1200px' }}
        maximizable
        modal
        onHide={() => setCreateRoleDocOpen(false)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" className="p-button-text" onClick={() => setCreateRoleDocOpen(false)} />
            <Button
              label="Speichern"
              icon="pi pi-check"
              loading={savingRoleDoc}
              disabled={!newDocTitle.trim() || !newDocContent.trim()}
              onClick={handleCreateRoleDoc}
            />
          </div>
        }
      >
        <div className="flex flex-column gap-3 pt-2 p-fluid">
          <div>
            <label className="block text-xs font-semibold mb-1">Zielrolle</label>
            <Dropdown
              value={newDocRole}
              options={ROLE_OPTIONS.filter((r) => r.value !== '')}
              onChange={(e) => setNewDocRole(e.value)}
            />
          </div>
          <div>
            <label className="block text-xs font-semibold mb-1">Titel *</label>
            <InputText
              value={newDocTitle}
              onChange={(e) => setNewDocTitle(e.target.value)}
              placeholder="z. B. Schulungsleitfaden Freigabe-Workflow"
            />
          </div>
          <div>
            <label className="block text-xs font-semibold mb-1">Inhalt (Markdown) *</label>
            <InputTextarea
              rows={8}
              value={newDocContent}
              onChange={(e) => setNewDocContent(e.target.value)}
              placeholder="Schritt-für-Schritt-Anleitung, Checkliste oder Architekturvorgabe..."
            />
          </div>
        </div>
      </Dialog>
    </div>
  );
};
