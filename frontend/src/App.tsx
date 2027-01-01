import React, { useEffect } from 'react';
import { BrowserRouter, Navigate, Routes, Route } from 'react-router-dom';
import { ReleaseGateProvider } from './context/ReleaseGateContext';
import { ProjectProvider } from './context/ProjectContext';
import { MaintenanceProvider } from './context/MaintenanceContext';
import { AppShell } from './components/AppShell';
import { WriteLoginGate } from './components/WriteLoginGate';
import { DashboardPage } from './pages/DashboardPage';
import { TasksPage } from './pages/TasksPage';
import { ProjectsPage } from './pages/ProjectsPage';
import { ApplicationsPage } from './pages/ApplicationsPage';
import { CodeMapPage } from './pages/CodeMapPage';
import { AiStudioPage } from './pages/AiStudioPage';
import { PulsePage } from './pages/PulsePage';
import { CompliancePage } from './pages/CompliancePage';
import { InboxPage } from './pages/InboxPage';
import { IncidentsPage } from './pages/IncidentsPage';
import { ShortLinkPage } from './pages/ShortLinkPage';
import { ServiceDeskPage } from './pages/ServiceDeskPage';
import { SpecsPage } from './pages/SpecsPage';
import { SettingsPage } from './pages/SettingsPage';
import { DocsTrainingPage } from './pages/DocsTrainingPage';
import { LogsPage } from './pages/LogsPage';
import { WhiteboardPage } from './pages/WhiteboardPage';
import { useUser } from './context/UserContext';
import { basePath } from './utils/basePath';

function AdminOnly({ children }: { children: React.ReactNode }) {
  const { currentUser } = useUser();
  return currentUser.role === 'ADMIN' ? children : <p role="alert">Diese Seite erfordert die Rolle ADMIN.</p>;
}

export const App: React.FC = () => {
  useEffect(() => {
    const OVERLAY_SELECTOR =
      '.p-dropdown-panel, .p-multiselect-panel, .p-autocomplete-panel, .p-datepicker.p-component-overlay, .p-cascadeselect-panel, .p-treeselect-panel';

    const handleGlobalScroll = (event: Event) => {
      if (!document.querySelector(OVERLAY_SELECTOR)) return;
      const target = event.target;
      if (target instanceof Element && target.closest(OVERLAY_SELECTOR)) {
        return;
      }
      document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    };

    window.addEventListener('scroll', handleGlobalScroll, true);
    return () => window.removeEventListener('scroll', handleGlobalScroll, true);
  }, []);

  return (
      <ProjectProvider>
        <BrowserRouter basename={`${basePath()}/`}>
          <ReleaseGateProvider>
            <WriteLoginGate />
            <MaintenanceProvider>
            <AppShell>
              <Routes>
                <Route path="/" element={<DashboardPage />} />
                <Route path="/tasks" element={<TasksPage />} />
                <Route path="/inbox" element={<InboxPage />} />
                <Route path="/incidents" element={<IncidentsPage />} />
                <Route path="/projects" element={<ProjectsPage />} />
                <Route path="/applications" element={<ApplicationsPage />} />
                <Route path="/code-map" element={<CodeMapPage />} />
                <Route path="/specs" element={<SpecsPage />} />
                <Route path="/whiteboards" element={<WhiteboardPage />} />
                <Route path="/docs" element={<DocsTrainingPage />} />
                <Route path="/servicedesk" element={<AdminOnly><ServiceDeskPage /></AdminOnly>} />
                <Route path="/verarbeitungsverzeichnis" element={<CompliancePage section="gdpr" />} />
                <Route path="/schwachstellen" element={<AdminOnly><CompliancePage section="cve" /></AdminOnly>} />
                <Route path="/compliance" element={<Navigate to="/verarbeitungsverzeichnis" replace />} />
                <Route path="/ai" element={<AiStudioPage />} />
                <Route path="/pulse" element={<PulsePage />} />
                <Route path="/logs" element={<AdminOnly><LogsPage /></AdminOnly>} />
                <Route path="/settings/*" element={<SettingsPage />} />
                <Route path="*" element={<ShortLinkPage />} />
              </Routes>
            </AppShell>
            </MaintenanceProvider>
          </ReleaseGateProvider>
        </BrowserRouter>
      </ProjectProvider>
  );
};

export default App;
