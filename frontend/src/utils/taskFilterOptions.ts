import type { Project, TaskReleaseOption } from '../types';
import { isClosedRelease } from './closedFilter';

export function projectFilterOptions(projects: Project[]) {
  return projects.map((project) => ({ label: project.name, value: project.id }));
}

export function releaseFilterOptions(releases: TaskReleaseOption[], showClosed: boolean, selected: string | null) {
  return [
    { label: 'Alle Releases', value: null },
    ...releases
      .filter((option) => showClosed || !isClosedRelease(option) || option.id === selected)
      .map((option) => ({ label: option.label, value: option.id })),
  ];
}
