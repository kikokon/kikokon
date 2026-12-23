import type { Project, ProjectThread } from '../types';

export function resolveThreadDeepLink(
  href: string,
  projects: Project[],
): { thread: ProjectThread | null; pathname: string; search: string; notFound?: boolean } | null {
  const url = new URL(href, 'http://localhost');
  const id = url.searchParams.get('thread');
  if (!id) return null;
  const thread = projects.flatMap((project) => project.threads || []).find((item) => item.id === id) || null;
  url.searchParams.delete('thread');
  return {
    thread,
    pathname: url.pathname,
    search: url.search,
    ...(thread ? {} : { notFound: true }),
  };
}

export function toggleSelectedThread(current: string | null, clicked: string | null): string | null {
  return current === clicked ? null : clicked;
}
