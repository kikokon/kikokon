import React, { createContext, useContext, useEffect, useState } from 'react';
import { api } from '../api/client';
import { Project } from '../types';
import { appLocalStorage } from '../utils/appStorage';

interface ProjectContextValue {
  projects: Project[];
  activeProjectId: string | null;
  activeProject: Project | null;
  setActiveProjectId: (id: string | null) => void;
  refreshProjects: () => void;
}

const ProjectContext = createContext<ProjectContextValue>({
  projects: [],
  activeProjectId: null,
  activeProject: null,
  setActiveProjectId: () => undefined,
  refreshProjects: () => undefined,
});

const STORAGE_KEY = 'tw_global_project_id';

export const ProjectProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [projects, setProjects] = useState<Project[]>([]);
  const [activeProjectId, setActiveProjectIdState] = useState<string | null>(() => {
    try {
      return appLocalStorage.getItem(STORAGE_KEY) || null;
    } catch {
      return null;
    }
  });

  const refreshProjects = () => {
    api
      .getProjects()
      .then((list) => {
        setProjects(list);
        if (activeProjectId && !list.some((p) => p.id === activeProjectId)) {
          setActiveProjectIdState(null);
        }
      })
      .catch(() => null);
  };

  useEffect(() => {
    refreshProjects();
  }, []);

  const setActiveProjectId = (id: string | null) => {
    setActiveProjectIdState(id);
    try {
      if (id) {
        appLocalStorage.setItem(STORAGE_KEY, id);
      } else {
        appLocalStorage.removeItem(STORAGE_KEY);
      }
    } catch {
      // ignore storage errors
    }
  };

  const activeProject = projects.find((p) => p.id === activeProjectId) || null;

  return (
    <ProjectContext.Provider
      value={{ projects, activeProjectId, activeProject, setActiveProjectId, refreshProjects }}
    >
      {children}
    </ProjectContext.Provider>
  );
};

export const useActiveProject = () => useContext(ProjectContext);
