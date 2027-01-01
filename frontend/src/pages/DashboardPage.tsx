import React, { useEffect, useRef, useState } from 'react';
import { Card } from 'primereact/card';
import { Button } from 'primereact/button';
import { Tag } from 'primereact/tag';
import { ProgressBar } from 'primereact/progressbar';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import { useActiveProject } from '../context/ProjectContext';
import { useSettings } from '../context/SettingsContext';
import { useUser } from '../context/UserContext';
import { canDeployOrPromote } from '../utils/permissions';
import { Task, PromptLog, PipelineStatus, Project, DashboardOverview } from '../types';
import { DashboardStatusCards } from '../components/DashboardStatusCards';

export const DashboardPage: React.FC = () => {
  const { activeProjectId } = useActiveProject();
  const { settings } = useSettings();
  const { currentUser } = useUser();
  const allowDeploy = canDeployOrPromote(currentUser.role);
  const isAdmin = currentUser.role === 'ADMIN';
  const [tasks, setTasks] = useState<Task[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [prompts, setPrompts] = useState<PromptLog[]>([]);
  const [pulseSummary, setPulseSummary] = useState<any>(null);
  const [pipeline, setPipeline] = useState<PipelineStatus | null>(null);
  const [isDeploying, setIsDeploying] = useState(false);
  const [deployResult, setDeployResult] = useState<string | null>(null);
  const [overview, setOverview] = useState<DashboardOverview | null>(null);
  const [overviewFailed, setOverviewFailed] = useState(false);
  const overviewRequest = useRef(0);

  const loadOverview = () => {
    // TW-411: eigene Anfrage, damit ein Ausfall der Statuskarten das übrige Dashboard nicht betrifft
    const requestId = ++overviewRequest.current;
    api
      .getDashboardOverview(activeProjectId)
      .then((data) => {
        if (requestId !== overviewRequest.current) return; // Antwort zu einer älteren Projektauswahl
        setOverview(data);
        setOverviewFailed(false);
      })
      .catch(() => {
        if (requestId !== overviewRequest.current) return;
        setOverview(null);
        setOverviewFailed(true);
      });
  };

  const loadData = () => {
    loadOverview();
    Promise.all([
      api.getTasks(activeProjectId ? { project_id: activeProjectId } : undefined).catch(() => []),
      api.getProjects().catch(() => []),
      isAdmin ? api.getPromptLogs().catch(() => []) : [],
      api.getPulseSummary().catch(() => null),
      api.getPipelineStatus().catch(() => null),
      api.getBuildRuns().catch(() => []),
    ]).then(([tasksData, projectsData, promptData, pulseData, pipelineData]) => {
      setTasks(tasksData);
      setProjects(activeProjectId ? projectsData.filter((p) => p.id === activeProjectId) : projectsData);
      setPrompts(promptData);
      setPulseSummary(pulseData);
      setPipeline(pipelineData);
    });
  };

  useEffect(() => {
    loadData();
  }, [activeProjectId, isAdmin]);

  const handleTriggerDeploy = async () => {
    setIsDeploying(true);
    setDeployResult(null);
    try {
      const res = await api.triggerDeploy();
      setDeployResult(res.message);
      loadData();
    } catch (err: any) {
      // Beim Update startet Watchtower auch das Backend neu; die Antwort kann dabei abreißen.
      setDeployResult(
        err instanceof TypeError
          ? 'Verbindung zum Backend unterbrochen. Falls das Update läuft, startet der Stack gerade neu. Bitte in etwa einer Minute neu laden.'
          : err.message || 'Deployment Trigger fehlgeschlagen'
      );
    } finally {
      setIsDeploying(false);
    }
  };

  const totalTasks = tasks.length;
  const completedTasks = tasks.filter((t) => t.status === 'DONE').length;
  const progressPercent = totalTasks > 0 ? Math.round((completedTasks / totalTasks) * 100) : 0;
  const registryDisplay =
    pipeline?.latest_build?.image_tag?.trim() ||
    settings.forgejo_base_url?.trim() ||
    'Nicht konfiguriert';
  return (
    <div className="p-2 sm:p-4 max-w-7xl mx-auto flex flex-column gap-3 sm:gap-4">
      {/* Hero Header */}
      <div className="surface-card p-3 sm:p-4 border-round shadow-1 border-1 surface-border flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-3">
        <div>
          <span className="text-purple-600 font-semibold text-xs tracking-wider uppercase">
            START
          </span>
          <h2 className="text-xl sm:text-2xl font-bold text-900 m-0 mt-1">Übersicht</h2>
          <p className="text-600 m-0 mt-1 text-xs sm:text-sm">
            Aktueller Stand zu Aufgaben, Projekten, KI-Läufen und offenen Freigaben.
          </p>
        </div>
        <div className="flex flex-wrap gap-2 w-full md:w-auto">
          <Link to="/tasks" className="p-button p-component p-button-sm no-underline">
            <span className="p-button-icon p-button-icon-left pi pi-plus" aria-hidden="true" />
            <span className="p-button-label">Neuer Task</span>
          </Link>
          <Link to="/ai" className="p-button p-component p-button-outlined p-button-sm no-underline">
            <span className="p-button-icon p-button-icon-left pi pi-sparkles" aria-hidden="true" />
            <span className="p-button-label">AI Studio</span>
          </Link>
        </div>
      </div>

      {/* KPI Stats Grid */}
      <div className="grid">
        <div className="col-12 sm:col-6 lg:col-3">
          <Link to="/tasks" className="no-underline block h-full">
            <Card className="h-full border-1 surface-border shadow-1 hover:shadow-2 transition-duration-150 cursor-pointer">
              <div className="flex justify-content-between mb-2">
                <div>
                  <span className="block text-500 font-medium mb-1 text-xs">Aufgaben gesamt</span>
                  <div className="text-900 font-bold text-2xl">{totalTasks}</div>
                </div>
                <div className="flex align-items-center justify-content-center bg-blue-100 border-round w-3rem h-3rem flex-shrink-0">
                  <i className="pi pi-check-square text-blue-600 text-lg"></i>
                </div>
              </div>
              <ProgressBar value={progressPercent} showValue={false} style={{ height: '6px' }} />
              <div className="flex align-items-center justify-content-between mt-2 text-xs text-500">
                <span>{completedTasks} von {totalTasks} erledigt ({progressPercent}%)</span>
                <i className="pi pi-arrow-right text-xs text-blue-600" />
              </div>
            </Card>
          </Link>
        </div>

        <div className="col-12 sm:col-6 lg:col-3">
          <Card className="h-full border-1 surface-border shadow-1 hover:shadow-2 transition-duration-150">
            <Link to="/projects" className="no-underline block">
              <div className="flex justify-content-between mb-2">
                <div>
                  <span className="block text-500 font-medium mb-1 text-xs">Verwaltete Projekte</span>
                  <div className="text-900 font-bold text-2xl">{projects.length}</div>
                </div>
                <div className="flex align-items-center justify-content-center bg-purple-100 border-round w-3rem h-3rem flex-shrink-0">
                  <i className="pi pi-folder text-purple-600 text-lg"></i>
                </div>
              </div>
              <div className="flex align-items-center justify-content-between text-xs text-purple-700 font-medium">
                <span>{projects.filter((p) => p.status === 'ACTIVE').length} aktive Projekte</span>
                <i className="pi pi-arrow-right text-xs" />
              </div>
            </Link>
            {projects.length > 0 && (
              <div className="flex flex-wrap gap-1 mt-2 pt-2 border-top-1 surface-border">
                {projects
                  .filter((p) => p.status === 'ACTIVE')
                  .slice(0, 3)
                  .map((p) => (
                    <Link
                      key={p.id}
                      to={`/projects?project=${p.id}`}
                      className="tw-touch-target inline-flex align-items-center text-xs bg-purple-50 text-purple-800 hover:bg-purple-100 px-2 py-1 border-round no-underline font-medium max-w-full"
                    >
                      <span className="white-space-nowrap overflow-hidden text-overflow-ellipsis">{p.name}</span>
                    </Link>
                  ))}
              </div>
            )}
          </Card>
        </div>

        <div className="col-12 sm:col-6 lg:col-3">
          <Link to="/ai" className="no-underline block h-full">
            <Card className="h-full border-1 surface-border shadow-1 hover:shadow-2 transition-duration-150 cursor-pointer">
              <div className="flex justify-content-between mb-2">
                <div>
                  <span className="block text-500 font-medium mb-1 text-xs">CI/CD &amp; Deployment</span>
                  <div className="text-900 font-bold text-2xl">
                    {pipeline?.latest_build ? pipeline.latest_build.commit_sha.slice(0, 7) : 'main'}
                  </div>
                </div>
                <div className="flex align-items-center justify-content-center bg-indigo-100 border-round w-3rem h-3rem flex-shrink-0">
                  <i className="pi pi-sync text-indigo-600 text-lg"></i>
                </div>
              </div>
              <div className="flex align-items-center justify-content-between text-xs text-green-600 font-medium">
                <span>Forgejo + Worker-Runner • {pipeline?.success_rate_percent || 100}%</span>
                <i className="pi pi-arrow-right text-xs text-indigo-600" />
              </div>
            </Card>
          </Link>
        </div>

        <div className="col-12 sm:col-6 lg:col-3">
          <Link to="/pulse" className="no-underline block h-full">
            <Card className="h-full border-1 surface-border shadow-1 hover:shadow-2 transition-duration-150 cursor-pointer">
              <div className="flex justify-content-between mb-2">
                <div>
                  <span className="block text-500 font-medium mb-1 text-xs">Team-Pulse Reibung</span>
                  <div className="text-900 font-bold text-2xl">
                    {pulseSummary ? `${pulseSummary.average_friction} / 5` : 'N/A'}
                  </div>
                </div>
                <div className="flex align-items-center justify-content-center bg-orange-100 border-round w-3rem h-3rem flex-shrink-0">
                  <i className="pi pi-heart-fill text-orange-600 text-lg"></i>
                </div>
              </div>
              <div className="flex align-items-center justify-content-between text-xs text-500">
                <span>{pulseSummary ? `${pulseSummary.total_entries} Feedback-Einträge` : 'Kein Feedback'}</span>
                <i className="pi pi-arrow-right text-xs text-orange-600" />
              </div>
            </Card>
          </Link>
        </div>
      </div>

      {/* TW-411: Statuskarten Automatik, KI-Läufe, Warteschlange und nächste Releases */}
      <DashboardStatusCards data={overview} failed={overviewFailed} projectId={activeProjectId} />

      {/* CI/CD & Deployment Hub Card */}
      <Card title="CI/CD Pipeline & Watchtower Deployment" className="shadow-1 border-1 surface-border">
        <div className="flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-3 mb-3">
          <div className="flex align-items-start sm:align-items-center gap-3">
            <div className="flex align-items-center justify-content-center bg-indigo-50 border-round w-3rem h-3rem flex-shrink-0">
              <i className="pi pi-cloud-upload text-indigo-600 text-xl"></i>
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap align-items-center gap-2">
                <span className="font-bold text-900">Forgejo Actions & Watchtower Pipeline</span>
                <Tag severity="success" value="ARM64 (Raspberry Pi)" />
                <Tag severity="info" value="Forgejo Registry" />
              </div>
              <span className="text-xs text-500 block mt-1">
                Automatisierte Tests bei jedem Push über den Worker-Runner, lokaler Image-Build & Update per Watchtower
              </span>
            </div>
          </div>
          {allowDeploy && (
            <div className="flex flex-wrap align-items-center gap-2 w-full md:w-auto">
              <Button
                label="Stack auf Pi aktualisieren (Deploy)"
                icon="pi pi-refresh"
                className="p-button-outlined p-button-sm w-full md:w-auto"
                onClick={handleTriggerDeploy}
                loading={isDeploying}
              />
            </div>
          )}
        </div>

        {deployResult && (
          <div className="p-2 mb-3 bg-surface-50 border-round border-1 surface-border text-xs text-700">
            <i className="pi pi-info-circle mr-1 text-purple-600"></i>
            {deployResult}
          </div>
        )}

        {/* Pipeline Details */}
        <div className="grid text-xs">
          <div className="col-12 md:col-4">
            <div className="p-2 surface-50 border-round border-1 surface-border">
              <span className="text-500 font-medium block mb-1">Quality Gate:</span>
              <span className="font-semibold text-800">
                <i className="pi pi-check-circle text-green-600 mr-1"></i>
                Django Check & Tests, Oxlint, Vitest
              </span>
            </div>
          </div>
          <div className="col-12 md:col-4">
            <div className="p-2 surface-50 border-round border-1 surface-border">
              <span className="text-500 font-medium block mb-1">Container Registry:</span>
              <span className="font-mono text-700">
                {registryDisplay}
              </span>
            </div>
          </div>
          <div className="col-12 md:col-4">
            <div className="p-2 surface-50 border-round border-1 surface-border">
              <span className="text-500 font-medium block mb-1">Target Host:</span>
              <span className="font-semibold text-800">
                <i className="pi pi-server text-indigo-600 mr-1"></i>
                Raspberry Pi (Watchtower HTTP-API)
              </span>
            </div>
          </div>
        </div>
      </Card>

      {/* Main Content Split: Recent Tasks & AI Activity */}
      <div className="grid">
        <div className="col-12 lg:col-8">
          <Card title="Aktuelle Tasks" className="shadow-1 border-1 surface-border h-full">
            {tasks.length === 0 ? (
              <div className="p-4 text-center text-500 text-sm">
                Noch keine Tasks angelegt. Klicke auf "Neuer Task", um loszulegen!
              </div>
            ) : (
              <div className="flex flex-column gap-2">
                {tasks.slice(0, 5).map((task) => (
                  <Link
                    key={task.id}
                    to={`/tasks?task=${task.id}&returnTo=${encodeURIComponent('/')}&returnLabel=${encodeURIComponent('Übersicht')}`}
                    className="p-3 border-round surface-50 hover:surface-100 transition-colors border-1 surface-border flex align-items-center justify-content-between no-underline"
                  >
                    <div>
                      <div className="flex align-items-center gap-2">
                        <span className="font-semibold text-sm text-900">{task.title}</span>
                        {task.device_target && (
                          <span className="text-xs text-500 bg-white px-2 py-0.5 border-round border-1 surface-border">
                            {task.device_target}
                          </span>
                        )}
                      </div>
                      <span className="text-xs text-500 mt-1 block">
                        {task.category} • Priorität: {task.priority} • {task.snippet_count || 0} Code-Snippets
                      </span>
                    </div>
                    <div className="flex align-items-center gap-2">
                      <Tag
                        value={task.status}
                        severity={
                          task.status === 'DONE'
                            ? 'success'
                            : task.status === 'IN_PROGRESS'
                            ? 'info'
                            : task.status === 'REVIEW'
                            ? 'warning'
                            : 'secondary'
                        }
                      />
                    </div>
                  </Link>
                ))}
              </div>
            )}
          </Card>
        </div>

        <div className="col-12 lg:col-4">
          <Card title="KI-Aktivität" className="shadow-1 border-1 surface-border h-full">
            {!isAdmin ? (
              <p className="text-sm text-600">Die Prompt-Historie ist für Administratoren verfügbar.</p>
            ) : prompts.filter((p) => !(p.response_text || '').startsWith('[SIMULIERTER FALLBACK')).length === 0 ? (
              <div className="p-4 text-center text-500 text-sm">
                Noch keine KI-Läufe protokolliert. Nutze das KI-Studio oder @-Erwähnungen in Kommentaren.
              </div>
            ) : (
              <div className="flex flex-column gap-3">
                {prompts
                  .filter((p) => !(p.response_text || '').startsWith('[SIMULIERTER FALLBACK'))
                  .slice(0, 4)
                  .map((p) => (
                  <Link
                    key={p.id}
                    to={`/ai?prompt=${p.id}&returnTo=${encodeURIComponent('/')}&returnLabel=${encodeURIComponent('Übersicht')}`}
                    className="p-2 border-bottom-1 surface-border no-underline block hover:surface-50 border-round"
                  >
                    <div className="flex justify-content-between text-xs font-semibold text-700">
                      <span>{p.model_name || p.prompt_purpose}</span>
                      <span className="text-500">{p.duration_ms} ms</span>
                    </div>
                    <p className="text-xs text-600 m-0 mt-1 line-clamp-2">
                      {p.user_prompt.slice(0, 100)}...
                    </p>
                  </Link>
                ))}
              </div>
            )}
          </Card>
        </div>
      </div>
    </div>
  );
};
