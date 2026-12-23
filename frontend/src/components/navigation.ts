export interface NavEntry {
  to: string;
  label: string;
  icon: string;
  badge?: string;
}

export interface NavGroup {
  heading: string;
  items: NavEntry[];
}

export const NAV_GROUPS: NavGroup[] = [
  {
    heading: 'START',
    items: [{ to: '/', label: 'Übersicht', icon: 'pi pi-home' }],
  },
  {
    heading: 'ARBEIT',
    items: [
      { to: '/tasks', label: 'Aufgabenboard', icon: 'pi pi-list-check' },
      { to: '/ai', label: 'KI-Studio', icon: 'pi pi-sparkles' },
      { to: '/inbox', label: 'Posteingang', icon: 'pi pi-inbox' },
      { to: '/servicedesk', label: 'Service Desk', icon: 'pi pi-ticket' },
    ],
  },
  {
    heading: 'WISSEN & QUALITÄT',
    items: [
      { to: '/projects', label: 'Projekte', icon: 'pi pi-folder' },
      { to: '/code-map', label: 'Code-Karte', icon: 'pi pi-map' },
      { to: '/specs', label: 'Spezifikationen', icon: 'pi pi-file-edit' },
      { to: '/whiteboards', label: 'Whiteboard', icon: 'pi pi-pencil' },
      { to: '/docs', label: 'Doku & Schulung', icon: 'pi pi-book' },
      { to: '/verarbeitungsverzeichnis', label: 'Verarbeitungsverzeichnis', icon: 'pi pi-database' },
      { to: '/schwachstellen', label: 'Schwachstellen', icon: 'pi pi-shield' },
    ],
  },
  {
    heading: 'BETRIEB',
    items: [
      { to: '/pulse', label: 'Team-Puls', icon: 'pi pi-heart-fill' },
      { to: '/logs', label: 'System-Logs', icon: 'pi pi-file-o' },
      { to: '/settings', label: 'Einstellungen', icon: 'pi pi-cog' },
      { to: '/ai?tab=help', label: 'Hilfe', icon: 'pi pi-question-circle' },
    ],
  },
];

export const ROUTE_TITLES: Record<string, string> = {
  '/': 'Übersicht',
  '/tasks': 'Aufgabenboard',
  '/ai': 'KI-Studio',
  '/inbox': 'Posteingang',
  '/servicedesk': 'Service Desk',
  '/projects': 'Projekte',
  '/applications': 'Anwendungen',
  '/code-map': 'Code-Karte',
  '/specs': 'Spezifikationen',
  '/whiteboards': 'Whiteboard',
  '/docs': 'Doku & Schulung',
  '/verarbeitungsverzeichnis': 'Verarbeitungsverzeichnis',
  '/schwachstellen': 'Schwachstellen',
  '/pulse': 'Team-Puls',
  '/logs': 'System-Logs',
  '/settings': 'Einstellungen',
};
