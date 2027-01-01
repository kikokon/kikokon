import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Dropdown } from 'primereact/dropdown';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useActiveProject } from '../context/ProjectContext';
import { SpecificationUploadModal } from '../components/SpecificationUploadModal';
import { ThreadDocsModal } from '../components/ThreadDocsModal';
import { Project, ProjectThread, Task } from '../types';
import { currentThread } from '../utils/currentThread';

export const SpecsPage: React.FC = () => {
  const navigate = useNavigate();
  const { projects, activeProjectId, refreshProjects } = useActiveProject();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loading, setLoading] = useState(true);

  const [uploadVisible, setUploadVisible] = useState(false);
  const [uploadProjectId, setUploadProjectId] = useState<string>('');

  const [docsVisible, setDocsVisible] = useState(false);
  const [docsProjectId, setDocsProjectId] = useState<string>('');
  const [docsThread, setDocsThread] = useState<ProjectThread | null>(null);

  const loadData = async () => {
    setLoading(true);
    try {
      const taskList = await api.getTasks(
        activeProjectId ? { project_id: activeProjectId } : undefined
      );
      setTasks(taskList);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
  }, [activeProjectId]);

  useEffect(() => {
    if (activeProjectId) {
      setUploadProjectId(activeProjectId);
    } else if (projects.length > 0 && !uploadProjectId) {
      setUploadProjectId(projects[0].id);
    }
  }, [activeProjectId, projects, uploadProjectId]);

  const visibleProjects = activeProjectId
    ? projects.filter((p) => p.id === activeProjectId)
    : projects;

  const specThreads = visibleProjects.flatMap((p) =>
    (p.threads || []).map((th) => ({ project: p, thread: th }))
  );

  const specTasks = tasks.filter((t) => t.is_for_developer);
  const selectedUploadProject: Project | null =
    projects.find((p) => p.id === uploadProjectId) || null;

  return (
    <div className="p-3 sm:p-4 max-w-screen-xl mx-auto flex flex-column gap-4">
      <div className="flex flex-wrap align-items-center justify-content-between gap-3">
        <div>
          <div className="text-xs font-bold text-500 tracking-wider">WISSEN &amp; QUALITÄT</div>
          <h2 className="m-0 text-2xl font-bold text-900">Spezifikationen</h2>
          <p className="m-0 mt-1 text-sm text-600">
            Lastenhefte einreichen, fachliche Anforderungen strukturieren und technische Specs je Feature-Thread pflegen.
          </p>
        </div>

        <div className="flex flex-wrap align-items-center gap-2">
          {projects.length > 1 && !activeProjectId && (
            <Dropdown
              value={uploadProjectId}
              options={projects.map((p) => ({ label: p.name, value: p.id }))}
              onChange={(e) => setUploadProjectId(e.value)}
              className="p-inputtext-sm"
              placeholder="Projekt wählen..."
            />
          )}
          <Button
            type="button"
            size="small"
            icon="pi pi-upload"
            label="Lastenheft / Spec einreichen"
            disabled={!selectedUploadProject}
            onClick={() => setUploadVisible(true)}
          />
        </div>
      </div>

      {/* Thread-Spezifikationen & Living Docs */}
      <Card title={`Feature-Thread-Spezifikationen (${specThreads.length})`} className="shadow-1 border-1 surface-border">
        {specThreads.length === 0 ? (
          <div className="text-sm text-500 py-3">Keine Feature-Threads im aktuellen Bereich vorhanden.</div>
        ) : (
          <div className="flex flex-column gap-2">
            {specThreads.map(({ project, thread }) => (
              <div
                key={thread.id}
                className="p-3 border-1 surface-border border-round bg-white flex flex-column md:flex-row md:align-items-center justify-content-between gap-2"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap align-items-center gap-2 mb-1">
                    {thread.thread_key && (
                      <Tag value={thread.thread_key} severity="info" className="font-mono" />
                    )}
                    <Tag value={project.name} severity="secondary" />
                    <Tag
                      value={thread.phase}
                      severity={thread.phase === 'SPECIFICATION' ? 'warning' : 'info'}
                    />
                    {thread.documentation_markdown && <Tag value="Doku vorhanden" severity="success" />}
                  </div>
                  <div className="text-sm font-bold text-900">{thread.title}</div>
                  {thread.objective && (
                    <div className="text-xs text-600 mt-1">{thread.objective}</div>
                  )}
                </div>

                <div className="flex align-items-center gap-2 flex-shrink-0">
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="secondary"
                    icon="pi pi-book"
                    label={thread.documentation_markdown ? 'Spec / Doku' : 'Doku erstellen'}
                    onClick={() => {
                      setDocsProjectId(project.id);
                      setDocsThread(thread);
                      setDocsVisible(true);
                    }}
                  />
                  <Button
                    type="button"
                    size="small"
                    outlined
                    icon="pi pi-pencil"
                    label="Thread öffnen"
                    onClick={() => navigate(`/projects?project=${project.id}&thread=${thread.id}`)}
                  />
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>

      {/* Technische Spec-Tasks */}
      <Card title={`Technische Spec- & Dev-Tasks (${specTasks.length})`} className="shadow-1 border-1 surface-border">
        {loading ? (
          <div className="text-sm text-500 py-2">Lade Spezifikationen...</div>
        ) : specTasks.length === 0 ? (
          <div className="text-sm text-500 py-2">Keine technischen Spec-Tasks vorhanden.</div>
        ) : (
          <div className="flex flex-column gap-2">
            {specTasks.map((t) => (
              <div
                key={t.id}
                className="p-2 border-1 surface-border border-round bg-white flex align-items-center justify-content-between gap-2"
              >
                <div className="flex align-items-center gap-2 min-w-0">
                  <Tag value={t.status} severity={t.status === 'DONE' ? 'success' : 'info'} />
                  <span className="text-sm font-semibold text-900 white-space-nowrap overflow-hidden text-overflow-ellipsis">
                    {t.title}
                  </span>
                </div>
                <Button
                  type="button"
                  size="small"
                  outlined
                  severity="secondary"
                  label="Öffnen"
                  onClick={() => navigate(`/tasks?task=${t.id}`)}
                />
              </div>
            ))}
          </div>
        )}
      </Card>

      {selectedUploadProject && (
        <SpecificationUploadModal
          visible={uploadVisible}
          onHide={() => setUploadVisible(false)}
          projectId={selectedUploadProject.id}
          projectName={selectedUploadProject.name}
          onStructureCreated={loadData}
        />
      )}

      <ThreadDocsModal
        visible={docsVisible}
        onHide={() => setDocsVisible(false)}
        projectId={docsProjectId}
        thread={currentThread(projects, docsThread)}
        onDocsUpdated={() => {
          refreshProjects();
          void loadData();
        }}
      />
    </div>
  );
};
