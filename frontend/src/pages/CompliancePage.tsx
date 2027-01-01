import React, { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Card } from 'primereact/card';
import { DataTable } from 'primereact/datatable';
import { Column } from 'primereact/column';
import { Tag } from 'primereact/tag';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { Message } from 'primereact/message';
import { MultiSelect } from 'primereact/multiselect';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { api } from '../api/client';
import { useActiveProject } from '../context/ProjectContext';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { CheckCatalog, DataProcessingRecord, Project, SecurityAlert } from '../types';

interface CompliancePageProps {
  section?: 'gdpr' | 'cve';
}

type CveStatusFilter = 'ACTIVE' | 'ALL' | 'DISMISSED' | 'RESOLVED';
const CVE_STATUS_FILTERS: CveStatusFilter[] = ['ACTIVE', 'ALL', 'DISMISSED', 'RESOLVED'];

export const CompliancePage: React.FC<CompliancePageProps> = ({ section = 'gdpr' }) => {
  const navigate = useNavigate();
  const notify = useNotify();
  const { currentUser } = useUser();
  const { projects, activeProjectId } = useActiveProject();
  // Deep-Link aus den SBOM-Kennzahlen (TW-504): /schwachstellen?project=<id>&status=ACTIVE
  const [searchParams] = useSearchParams();
  const urlProjectId = searchParams.get('project') || '';
  const urlStatus = searchParams.get('status') as CveStatusFilter | null;
  const [gdprRecords, setGdprRecords] = useState<DataProcessingRecord[]>([]);
  const [securityAlerts, setSecurityAlerts] = useState<SecurityAlert[]>([]);
  const [checkCatalogs, setCheckCatalogs] = useState<CheckCatalog[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [deriving, setDeriving] = useState(false);

  // Prüfkatalog-Import Dialog (TW-429)
  const [catalogDialogVisible, setCatalogDialogVisible] = useState(false);
  const [catalogImportMode, setCatalogImportMode] = useState<'file' | 'repo'>('file');
  const [catalogFile, setCatalogFile] = useState<File | null>(null);
  const [catalogGitUrl, setCatalogGitUrl] = useState('');
  const [catalogFilePath, setCatalogFilePath] = useState('docs/governance/pruefkatalog.example.md');
  const [catalogRef, setCatalogRef] = useState('');
  const [importingCatalog, setImportingCatalog] = useState(false);

  // Create Modal
  const [createVisible, setCreateVisible] = useState(false);
  const [saving, setSaving] = useState(false);
  const [formProjectId, setFormProjectId] = useState<string | null>(null);
  const [activityName, setActivityName] = useState('');
  const [description, setDescription] = useState('');
  const [dataCategoriesText, setDataCategoriesText] = useState('');
  const [affectedGroups, setAffectedGroups] = useState('');
  const [systemsText, setSystemsText] = useState('');
  const [legalBasis, setLegalBasis] = useState('LEGAL_OBLIGATION');
  const [retentionPeriod, setRetentionPeriod] = useState('');
  const [technicalMeasures, setTechnicalMeasures] = useState('');

  // CVE Create Modal
  const [cveVisible, setCveVisible] = useState(false);
  const [savingCve, setSavingCve] = useState(false);
  const [cveProjectId, setCveProjectId] = useState<string | null>(null);
  const [cveIdInput, setCveIdInput] = useState('');
  const [cvePackage, setCvePackage] = useState('');
  const [cveVulnVer, setCveVulnVer] = useState('');
  const [cvePatchedVer, setCvePatchedVer] = useState('');
  const [cveSeverity, setCveSeverity] = useState('HIGH');
  const [cveSummary, setCveSummary] = useState('');
  const [cveAutoTask, setCveAutoTask] = useState(true);
  const [cveStatusFilter, setCveStatusFilter] = useState<CveStatusFilter>(() =>
    urlStatus && CVE_STATUS_FILTERS.includes(urlStatus) ? urlStatus : 'ACTIVE'
  );
  const [cveProjectFilterIds, setCveProjectFilterIds] = useState<string[]>(() =>
    urlProjectId ? [urlProjectId] : activeProjectId ? [activeProjectId] : []
  );
  const lastActiveProjectRef = useRef(activeProjectId);
  const [gdprProjectFilterIds, setGdprProjectFilterIds] = useState<string[]>(() =>
    activeProjectId ? [activeProjectId] : []
  );
  const [gdprSearch, setGdprSearch] = useState('');
  const [gdprLegalBasisFilter, setGdprLegalBasisFilter] = useState<string>('');
  const [ignoreAlertTarget, setIgnoreAlertTarget] = useState<SecurityAlert | null>(null);
  const [ignoreReason, setIgnoreReason] = useState('');

  useEffect(() => {
    setGdprProjectFilterIds(activeProjectId ? [activeProjectId] : []);
    // Projekt aus dem Deep-Link behalten, bis das aktive Projekt tatsächlich wechselt.
    if (urlProjectId && lastActiveProjectRef.current === activeProjectId) return;
    lastActiveProjectRef.current = activeProjectId;
    setCveProjectFilterIds(activeProjectId ? [activeProjectId] : []);
  }, [activeProjectId, urlProjectId]);

  const loadData = async () => {
    setLoading(true);
    setLoadError('');
    try {
      const [records, alerts, catalogs] = await Promise.all([
        api.getGdprRecords(),
        currentUser.role === 'ADMIN' ? api.getSecurityAlerts() : [],
        api.getCheckCatalogs().catch(() => [] as CheckCatalog[]),
      ]);
      setGdprRecords(records);
      setSecurityAlerts(alerts);
      setCheckCatalogs(catalogs);
    } catch (err) {
      // Bleibt sichtbar stehen: Ohne Meldung sähe eine gescheiterte Abfrage aus wie „keine Schwachstellen“
      setLoadError(err instanceof Error ? err.message : 'Daten konnten nicht geladen werden.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
  }, [activeProjectId]);

  // Projekte im Filter, für die das CI-Audit offene CVEs zählt, die Liste aber gar keinen Eintrag hat
  const openCveCount = (p: Project) =>
    (p.sbom_vuln_critical ?? 0) + (p.sbom_vuln_high ?? 0) + (p.sbom_vuln_medium ?? 0) + (p.sbom_vuln_low ?? 0);
  const missingAlertProjects =
    loading || loadError
      ? []
      : projects.filter(
          (p) =>
            (cveProjectFilterIds.length === 0 || cveProjectFilterIds.includes(p.id)) &&
            openCveCount(p) > 0 &&
            !securityAlerts.some((a) => a.project_id === p.id)
        );

  const openCreateModal = () => {
    setFormProjectId(activeProjectId);
    setActivityName('');
    setDescription('');
    setDataCategoriesText('');
    setAffectedGroups('');
    setSystemsText('');
    setLegalBasis('LEGAL_OBLIGATION');
    setRetentionPeriod('');
    setTechnicalMeasures('');
    setCreateVisible(true);
  };

  const handleSaveRecord = async () => {
    if (!activityName.trim()) return;
    setSaving(true);
    try {
      await api.createGdprRecord({
        project_id: formProjectId,
        activity_name: activityName.trim(),
        description: description.trim(),
        data_categories: dataCategoriesText
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean),
        affected_groups: affectedGroups.trim() || 'Mitarbeitende, Systemnutzer',
        processing_systems: systemsText
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean),
        legal_basis: legalBasis,
        retention_period: retentionPeriod.trim() || 'Bis zum Wegfall des Verarbeitungszwecks',
        technical_measures: technicalMeasures.trim() || 'TLS, OIDC/RBAC, Audit-Logging',
      });
      setCreateVisible(false);
      await loadData();
    } finally {
      setSaving(false);
    }
  };

  const handleImportCatalog = async (e: React.FormEvent) => {
    e.preventDefault();
    if (catalogImportMode === 'file' && !catalogFile) {
      notify.warn('Bitte eine Prüfkatalog-Datei (.md, .yaml, .json) auswählen.');
      return;
    }
    if (catalogImportMode === 'repo' && (!catalogGitUrl.trim() || !catalogFilePath.trim())) {
      notify.warn('Bitte Repository-URL und Dateipfad angeben.');
      return;
    }
    setImportingCatalog(true);
    try {
      const res =
        catalogImportMode === 'file' && catalogFile
          ? await api.importCheckCatalogFile(catalogFile)
          : await api.importCheckCatalog({
              git_url: catalogGitUrl.trim(),
              file_path: catalogFilePath.trim(),
              ref: catalogRef.trim(),
            });
      notify.success(
        `Prüfkatalog „${res.name}“ (v${res.version}) importiert (${res.section_count} Kapitel, ${res.item_count} Prüfpunkte).`
      );
      setCatalogDialogVisible(false);
      setCatalogFile(null);
      await loadData();
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Prüfkatalog-Import fehlgeschlagen.');
    } finally {
      setImportingCatalog(false);
    }
  };

  const handleDeleteCatalog = async (catalog: CheckCatalog) => {
    try {
      await api.deleteCheckCatalog(catalog.id);
      notify.info(`Prüfkatalog „${catalog.name}“ entfernt.`);
      await loadData();
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Prüfkatalog konnte nicht gelöscht werden.');
    }
  };

  const openCreateCveModal = () => {
    setCveProjectId(activeProjectId);
    setCveIdInput('');
    setCvePackage('');
    setCveVulnVer('');
    setCvePatchedVer('');
    setCveSeverity('HIGH');
    setCveSummary('');
    setCveAutoTask(true);
    setCveVisible(true);
  };

  const handleSaveCve = async () => {
    if (!cvePackage.trim() || !cveSummary.trim()) return;
    setSavingCve(true);
    try {
      await api.createSecurityAlert({
        project_id: cveProjectId,
        cve_id: cveIdInput.trim(),
        package_name: cvePackage.trim(),
        vulnerable_version: cveVulnVer.trim(),
        patched_version: cvePatchedVer.trim(),
        severity: cveSeverity,
        summary: cveSummary.trim(),
        auto_create_task: cveAutoTask,
      });
      setCveVisible(false);
      await loadData();
    } finally {
      setSavingCve(false);
    }
  };

  const handleDeriveFromProject = async () => {
    const targetProjects = activeProjectId
      ? projects.filter((p) => p.id === activeProjectId)
      : projects;
    if (targetProjects.length === 0) return;

    setDeriving(true);
    try {
      const existingKeys = new Set(
        gdprRecords.map((r) => `${r.project_id || ''}::${r.activity_name.toLowerCase()}`)
      );

      for (const proj of targetProjects) {
        const threads = proj.threads || [];
        const combinedText = `${proj.name} ${proj.description} ${threads.map((t) => `${t.title} ${t.description}`).join(' ')}`.toLowerCase();

        const candidates: Array<Partial<DataProcessingRecord>> = [
          {
            project_id: proj.id,
            activity_name: `Benutzer-Authentifizierung & Rollenprüfung (${proj.name})`,
            description: 'Verarbeitung von Benutzerkennungen, Dienststellen-OKZ und Rollen über OIDC / PVP.',
            data_categories: ['Benutzerkennung (userid/gid)', 'Name & E-Mail', 'Dienststelle (OKZ) & Rollen'],
            affected_groups: 'Landesbedienstete, Entwickler, Fachanwender',
            processing_systems: ['OIDC Proxy (Portalverbund)', 'OpenShift App', 'Audit-Log'],
            legal_basis: 'LEGAL_OBLIGATION',
            retention_period: 'Session-Dauer bzw. 90 Tage im Audit-Log',
            technical_measures: 'TLS 1.3, RS256 ID-Token-Prüfung, HttpOnly Session-Cookie, RBAC',
          },
          {
            project_id: proj.id,
            activity_name: `KI-Assistenz & Prompt-Protokollierung (${proj.name})`,
            description: 'Nachvollziehbare Protokollierung von KI-Anfragen, Token-Verbrauch und Review-Freigaben.',
            data_categories: ['Prompt-Metadaten', 'Benutzerkennung', 'Zeitstempel & Modellname'],
            affected_groups: 'Projektteam, Reviewer',
            processing_systems: ['AI-Gateway / LiteLLM', 'Worker / Forgejo'],
            legal_basis: 'LEGITIMATE_INTEREST',
            retention_period: '12 Monate gemäß Nachvollziehbarkeitspflicht',
            technical_measures: 'Kein Klartext-PII in Prompts, Guardrails, Human-in-the-Loop-Gate',
          },
        ];

        if (combinedText.includes('ogd') || combinedText.includes('antrag') || combinedText.includes('register')) {
          candidates.push({
            project_id: proj.id,
            activity_name: `Fachdaten- & Antragsverarbeitung (${proj.name})`,
            description: 'Verarbeitung von Antragsdaten, Gemeinde-/Registerabgleichen und Bescheiderstellung.',
            data_categories: ['Antragsdaten', 'Organisations-/Gemeindedaten', 'Protokolldaten'],
            affected_groups: 'Antragstellende, Sachbearbeitende',
            processing_systems: ['Fachverfahren-API', 'PostgreSQL'],
            legal_basis: 'LEGAL_OBLIGATION',
            retention_period: 'Gemäß gesetzlicher Aufbewahrungsfrist (7 Jahre)',
            technical_measures: 'Verschlüsselte DB, Mandanten-/Dienststellentrennung (OKZ)',
          });
        }

        for (const cand of candidates) {
          const key = `${cand.project_id || ''}::${(cand.activity_name || '').toLowerCase()}`;
          if (!existingKeys.has(key)) {
            await api.createGdprRecord(cand);
            existingKeys.add(key);
          }
        }
      }
      await loadData();
    } finally {
      setDeriving(false);
    }
  };

  return (
    <div className="p-2 sm:p-4 max-w-7xl mx-auto flex flex-column gap-3">
      {loadError && (
        <Message severity="error" className="w-full justify-content-start" text={`Laden fehlgeschlagen, die Liste ist nicht aktuell: ${loadError}`} />
      )}
      {/* Header */}
      <div className="surface-card p-3 sm:p-4 border-round shadow-1 border-1 surface-border flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-3">
        <div>
          <span className="text-purple-600 font-semibold text-xs uppercase tracking-wider">
            {section === 'gdpr' ? 'WISSEN & QUALITÄT • ART. 30 DSGVO' : 'WISSEN & QUALITÄT • CVE & SICHERHEIT'}
          </span>
          <h2 className="text-xl sm:text-2xl font-bold text-900 m-0 mt-1">
            {section === 'gdpr' ? 'Verarbeitungsverzeichnis' : 'Schwachstellen'}
          </h2>
          <p className="text-600 m-0 mt-1 text-xs sm:text-sm">
            {section === 'gdpr'
              ? 'Verzeichnis aller Verarbeitungstätigkeiten zu Datenflüssen, Rechtsgrundlagen und Löschfristen gemäß Art. 30 DSGVO.'
              : 'Sicherheitsmeldungen (CVEs), betroffene Pakete und automatische Behebungs-Tasks.'}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {section === 'gdpr' ? (
            <>
              <Button
                label="Aus Projekt ableiten"
                icon="pi pi-sparkles"
                outlined
                size="small"
                loading={deriving}
                onClick={handleDeriveFromProject}
              />
              <Button
                label="Verarbeitungstätigkeit"
                icon="pi pi-plus"
                size="small"
                onClick={openCreateModal}
              />
            </>
          ) : (
            <Button
              label="CVE melden"
              icon="pi pi-shield"
              severity="warning"
              size="small"
              onClick={openCreateCveModal}
            />
          )}
          <Button
            icon="pi pi-refresh"
            className="p-button-outlined p-button-sm"
            onClick={loadData}
            aria-label="Aktualisieren"
            tooltip="Aktualisieren"
          />
        </div>
      </div>

      {/* Fokussierte Tabelle je nach Bereich */}
      <Card className="shadow-1 border-1 surface-border p-0">
        {section === 'gdpr' ? (
          <div className="flex flex-column gap-2">
            <div className="flex flex-wrap align-items-center gap-2 pb-2 border-bottom-1 surface-border">
              <InputText
                value={gdprSearch}
                onChange={(e) => setGdprSearch(e.target.value)}
                placeholder="Suche (Tätigkeit, Datenkategorie, System)..."
                className="p-inputtext-sm flex-1"
                style={{ minWidth: '14rem' }}
              />
              <MultiSelect
                value={gdprProjectFilterIds}
                options={projects.map((p) => ({ label: p.name, value: p.id }))}
                onChange={(e) => setGdprProjectFilterIds(e.value || [])}
                placeholder="Alle Projekte"
                filter
                showClear
                maxSelectedLabels={1}
                selectedItemsLabel="{0} Projekte"
                className="p-inputtext-sm"
                style={{ minWidth: '12rem' }}
              />
              <Dropdown
                optionValue="value"
                value={gdprLegalBasisFilter}
                options={[
                  { label: 'Alle Rechtsgrundlagen', value: '' },
                  ...Array.from(new Set(gdprRecords.map((r) => r.legal_basis).filter(Boolean))).map(
                    (basis) => ({ label: basis, value: basis })
                  ),
                ]}
                optionLabel="label"
                onChange={(e) => setGdprLegalBasisFilter(e.value ?? '')}
                placeholder="Rechtsgrundlage"
                showClear={Boolean(gdprLegalBasisFilter)}
                className="p-inputtext-sm"
              />
            </div>
            <DataTable
              value={gdprRecords.filter((r) => {
                if (
                  gdprProjectFilterIds.length > 0 &&
                  (!r.project_id || !gdprProjectFilterIds.includes(r.project_id))
                ) {
                  return false;
                }
                if (gdprLegalBasisFilter && r.legal_basis !== gdprLegalBasisFilter) {
                  return false;
                }
                const q = gdprSearch.trim().toLowerCase();
                if (!q) return true;
                return [
                  r.activity_name,
                  r.project_name,
                  r.legal_basis,
                  ...(r.data_categories || []),
                  ...(r.processing_systems || []),
                ]
                  .filter(Boolean)
                  .join(' ')
                  .toLowerCase()
                  .includes(q);
              })}
              loading={loading}
              removableSort
              emptyMessage="Keine passenden Verarbeitungs-Einträge vorhanden."
              responsiveLayout="scroll"
              className="p-datatable-sm"
            >
            <Column
              field="activity_name"
              header="Verarbeitungstätigkeit"
              sortable
              body={(row: DataProcessingRecord) => (
                <div>
                  <span className="font-semibold text-900 block">{row.activity_name}</span>
                  <span className="text-xs text-500">{row.project_name || 'Global'}</span>
                </div>
              )}
            />
            <Column
              field="data_categories"
              header="Datenkategorien"
              body={(row: DataProcessingRecord) => (
                <div className="flex flex-wrap gap-1">
                  {(row.data_categories || []).map((cat, idx) => (
                    <span key={idx} className="text-xs bg-gray-100 text-gray-800 px-1.5 py-0.5 border-round">
                      {cat}
                    </span>
                  ))}
                </div>
              )}
            />
            <Column
              field="recipients"
              header="Empfänger / Systeme"
              body={(row: DataProcessingRecord) => (
                <span className="text-xs text-600">
                  {(row.processing_systems || []).join(', ') || 'Interne DB'}
                </span>
              )}
            />
            <Column
              field="legal_basis"
              header="Rechtsgrundlage"
              sortable
              body={(row: DataProcessingRecord) => (
                <Tag value={row.legal_basis} severity="info" className="text-xs" />
              )}
              style={{ width: '150px' }}
            />
            <Column
              field="retention_period"
              header="Aufbewahrung"
              sortable
              body={(row: DataProcessingRecord) => (
                <span className="text-xs text-500">{row.retention_period}</span>
              )}
            />
          </DataTable>
          </div>
        ) : (
          <div className="flex flex-column gap-2">
            <div className="flex flex-wrap align-items-center justify-content-between gap-2 pb-2 border-bottom-1 surface-border">
              <span className="text-xs text-600">
                CI-Builds (npm &amp; pip-audit) melden alle CVEs automatisch und dedupliziert, auch mittlere und niedrige.
                Nur HIGH/CRITICAL legen einen Task an; Ausnahmen erscheinen als „Ignoriert“, nicht mehr auftretende Funde werden auf main als behoben markiert.
              </span>
              <div className="flex flex-wrap align-items-center gap-2">
                <MultiSelect
                  value={cveProjectFilterIds}
                  options={projects.map((p) => ({ label: p.name, value: p.id }))}
                  onChange={(e) => setCveProjectFilterIds(e.value || [])}
                  placeholder="Alle Projekte"
                  filter
                  showClear
                  maxSelectedLabels={1}
                  selectedItemsLabel="{0} Projekte"
                  className="p-inputtext-sm"
                  style={{ minWidth: '12rem' }}
                />
                <Dropdown
                  value={cveStatusFilter}
                  options={[
                    { label: `Aktive CVEs (${securityAlerts.filter((a) => a.status !== 'DISMISSED' && a.status !== 'RESOLVED').length})`, value: 'ACTIVE' },
                    { label: `Alle (${securityAlerts.length})`, value: 'ALL' },
                    { label: `Ignoriert (${securityAlerts.filter((a) => a.status === 'DISMISSED').length})`, value: 'DISMISSED' },
                    { label: `Behoben (${securityAlerts.filter((a) => a.status === 'RESOLVED').length})`, value: 'RESOLVED' },
                  ]}
                  onChange={(e) => setCveStatusFilter(e.value)}
                  className="p-inputtext-sm"
                />
              </div>
            </div>
            {missingAlertProjects.length > 0 && (
              <Message
                severity="warn"
                className="w-full justify-content-start"
                text={`Das letzte CI-Audit zählt offene CVEs (${missingAlertProjects
                  .map((p) => `${p.name}: ${openCveCount(p)}`)
                  .join(', ')}), die Einzelmeldungen dazu fehlen hier aber. Die Liste ist also unvollständig.`}
              />
            )}
            <DataTable
              value={securityAlerts.filter((a) => {
                if (
                  cveProjectFilterIds.length > 0 &&
                  (!a.project_id || !cveProjectFilterIds.includes(a.project_id))
                ) {
                  return false;
                }
                if (cveStatusFilter === 'ACTIVE') return a.status !== 'DISMISSED' && a.status !== 'RESOLVED';
                if (cveStatusFilter === 'DISMISSED') return a.status === 'DISMISSED';
                if (cveStatusFilter === 'RESOLVED') return a.status === 'RESOLVED';
                return true;
              })}
              loading={loading}
              removableSort
              emptyMessage="Keine passenden Sicherheitswarnungen."
              responsiveLayout="scroll"
              className="p-datatable-sm"
            >
            <Column
              field="package_name"
              header="Paket & CVE"
              sortable
              body={(row: SecurityAlert) => (
                <div>
                  <span className="font-semibold text-900 block">{row.package_name}</span>
                  <span className="text-xs font-mono text-500">{row.cve_id || 'Security Advisory'}</span>
                  {row.source === 'CI_AUDIT' && (
                    <Tag value="CI-Audit" severity="secondary" className="text-xs ml-2" />
                  )}
                </div>
              )}
            />
            <Column
              field="project_name"
              header="Projekt"
              sortable
              body={(row: SecurityAlert) => (
                <span className="text-xs font-medium text-700">{row.project_name || '—'}</span>
              )}
              style={{ width: '150px' }}
            />
            <Column
              field="severity"
              header="Schweregrad"
              sortable
              body={(row: SecurityAlert) => (
                <Tag
                  value={row.severity}
                  severity={
                    row.severity === 'CRITICAL' ? 'danger' :
                    row.severity === 'HIGH' ? 'warning' : 'info'
                  }
                />
              )}
              style={{ width: '120px' }}
            />
            <Column
              field="summary"
              header="Beschreibung"
              body={(row: SecurityAlert) => (
                <span className="text-xs text-700">{row.summary}</span>
              )}
            />
            <Column
              field="patched_version"
              header="Fix-Version"
              sortable
              body={(row: SecurityAlert) =>
                row.patched_version ? (
                  <span className="text-xs font-mono text-green-700 bg-green-50 px-1.5 py-0.5 border-round font-semibold">
                    {row.patched_version}
                  </span>
                ) : (
                  <Tag
                    value="noch kein Fix"
                    severity="warning"
                    className="text-xs"
                    data-testid="cve-no-fix"
                  />
                )
              }
              style={{ width: '150px' }}
            />
            <Column
              field="status"
              header="Status"
              sortable
              body={(row: SecurityAlert) => {
                const map: Record<string, { label: string; severity: 'success' | 'danger' | 'warning' | 'secondary' }> = {
                  RESOLVED: { label: 'Behoben', severity: 'success' },
                  DISMISSED: { label: 'Ignoriert', severity: 'secondary' },
                  IN_PROGRESS: { label: 'In Behebung', severity: 'warning' },
                  OPEN: { label: 'Offen', severity: 'danger' },
                };
                const info = map[row.status] || { label: row.status, severity: 'danger' as const };
                return <Tag value={info.label} severity={info.severity} />;
              }}
              style={{ width: '125px' }}
            />
            <Column
              header="Aktionen"
              body={(row: SecurityAlert) => (
                <div className="flex align-items-center gap-1">
                  {row.created_task_id && (
                    <Button
                      type="button"
                      icon="pi pi-external-link"
                      text
                      rounded
                      size="small"
                      aria-label="Behebungs-Task öffnen"
                      tooltip="Behebungs-Task öffnen"
                      onClick={() => navigate(`/tasks?task=${row.created_task_id}`)}
                    />
                  )}
                  {row.status !== 'RESOLVED' && row.status !== 'DISMISSED' && (
                    <Button
                      type="button"
                      icon="pi pi-check"
                      text
                      rounded
                      size="small"
                      severity="success"
                      aria-label="Als behoben markieren"
                      tooltip="Als behoben markieren"
                      onClick={async () => {
                        await api.updateSecurityAlertStatus(row.id, { status: 'RESOLVED' });
                        notify.success('CVE als behoben markiert.');
                        loadData();
                      }}
                    />
                  )}
                  {row.status !== 'DISMISSED' ? (
                    <Button
                      type="button"
                      icon="pi pi-eye-slash"
                      text
                      rounded
                      size="small"
                      severity="secondary"
                      aria-label="Ignorieren (nicht betroffen / Fehlalarm – bleibt bei künftigen Builds ignoriert)"
                      tooltip="Ignorieren (nicht betroffen / Fehlalarm – bleibt bei künftigen Builds ignoriert)"
                      onClick={() => {
                        setIgnoreAlertTarget(row);
                        setIgnoreReason('');
                      }}
                    />
                  ) : (
                    <Button
                      type="button"
                      icon="pi pi-refresh"
                      text
                      rounded
                      size="small"
                      severity="info"
                      aria-label="Wieder aktivieren (Offen)"
                      tooltip="Wieder aktivieren (Offen)"
                      onClick={async () => {
                        await api.updateSecurityAlertStatus(row.id, { status: 'OPEN' });
                        notify.info('CVE wieder auf Offen gesetzt.');
                        loadData();
                      }}
                    />
                  )}
                </div>
              )}
              style={{ width: '130px' }}
            />
          </DataTable>
          </div>
        )}
      </Card>

      {section === 'gdpr' && (
        <Card className="shadow-1 border-1 surface-border">
          <div className="flex flex-column gap-3">
            <div className="flex flex-wrap align-items-center justify-content-between gap-2 pb-2 border-bottom-1 surface-border">
              <div>
                <h3 className="m-0 text-base font-bold text-900">
                  Prüfkataloge ({checkCatalogs.length})
                </h3>
                <span className="text-xs text-600">
                  Sicherheits- und Digitalisierungs-Prüfkataloge werden aus einer Datei (Markdown/YAML/JSON) oder einer Forgejo-Repo-URL importiert.
                </span>
              </div>
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-upload"
                label="Prüfkatalog importieren"
                onClick={() => {
                  setCatalogImportMode('file');
                  setCatalogFile(null);
                  setCatalogGitUrl('');
                  setCatalogFilePath('docs/governance/pruefkatalog.example.md');
                  setCatalogRef('');
                  setCatalogDialogVisible(true);
                }}
              />
            </div>

            <DataTable
              value={checkCatalogs}
              loading={loading}
              size="small"
              emptyMessage="Noch keine Prüfkataloge importiert."
              responsiveLayout="scroll"
              className="p-datatable-sm"
            >
              <Column
                field="name"
                header="Katalog"
                body={(row: CheckCatalog) => (
                  <div>
                    <span className="font-semibold text-900 block">{row.name}</span>
                    <span className="text-xs font-mono text-500">{row.slug}</span>
                  </div>
                )}
              />
              <Column
                field="version"
                header="Version"
                body={(row: CheckCatalog) => (
                  <Tag value={row.version ? `v${row.version}` : '–'} severity="info" />
                )}
              />
              <Column
                header="Umfang"
                body={(row: CheckCatalog) => (
                  <span className="text-xs text-700">
                    {row.section_count} Kapitel · {row.item_count} Prüfpunkte · {row.mandatory_rule_count} MUSS-Regeln
                  </span>
                )}
              />
              <Column
                field="source_type"
                header="Quelle"
                body={(row: CheckCatalog) => (
                  <span className="text-xs text-600" style={{ overflowWrap: 'anywhere' }}>
                    {row.source_type === 'REPO' ? `Repo (${row.source_path || row.source_url})` : `Datei (${row.source_path || 'Upload'})`}
                  </span>
                )}
              />
              <Column
                header="Aktionen"
                body={(row: CheckCatalog) => (
                  <Button
                    type="button"
                    size="small"
                    text
                    severity="danger"
                    icon="pi pi-trash"
                    aria-label={`Prüfkatalog ${row.name} löschen`}
                    onClick={() => void handleDeleteCatalog(row)}
                  />
                )}
              />
            </DataTable>
          </div>
        </Card>
      )}

      <Dialog
        header="Prüfkatalog importieren"
        visible={catalogDialogVisible}
        onHide={() => !importingCatalog && setCatalogDialogVisible(false)}
        style={{ width: 'min(92vw, 560px)' }}
        modal
      >
        <form onSubmit={handleImportCatalog} className="flex flex-column gap-3 pt-2">
          <div className="tw-toggle-bar gap-2">
            <Button
              type="button"
              size="small"
              outlined={catalogImportMode !== 'file'}
              icon="pi pi-upload"
              label="Datei hochladen"
              onClick={() => setCatalogImportMode('file')}
            />
            <Button
              type="button"
              size="small"
              outlined={catalogImportMode !== 'repo'}
              icon="pi pi-cloud-download"
              label="Repo-URL"
              onClick={() => setCatalogImportMode('repo')}
            />
          </div>

          {catalogImportMode === 'file' ? (
            <div>
              <label htmlFor="catalog-import-file" className="block text-xs font-bold mb-1">
                Prüfkatalog-Datei (.md, .yaml, .json) *
              </label>
              <input
                id="catalog-import-file"
                type="file"
                accept=".md,.markdown,.yaml,.yml,.json,text/markdown,application/json"
                onChange={(e) => setCatalogFile(e.target.files?.[0] || null)}
                className="w-full text-xs"
              />
            </div>
          ) : (
            <>
              <div>
                <label htmlFor="catalog-import-git-url" className="block text-xs font-bold mb-1">
                  Repository-URL (Forgejo) *
                </label>
                <InputText
                  id="catalog-import-git-url"
                  value={catalogGitUrl}
                  onChange={(e) => setCatalogGitUrl(e.target.value)}
                  placeholder="https://git.example.org/example-org/governance.git"
                  className="w-full p-inputtext-sm"
                  required
                />
              </div>
              <div className="grid">
                <div className="col-12 md:col-8">
                  <label htmlFor="catalog-import-file-path" className="block text-xs font-bold mb-1">
                    Dateipfad im Repository *
                  </label>
                  <InputText
                    id="catalog-import-file-path"
                    value={catalogFilePath}
                    onChange={(e) => setCatalogFilePath(e.target.value)}
                    placeholder="docs/governance/pruefkatalog.example.md"
                    className="w-full p-inputtext-sm"
                    required
                  />
                </div>
                <div className="col-12 md:col-4">
                  <label htmlFor="catalog-import-ref" className="block text-xs font-bold mb-1">
                    Branch / Commit
                  </label>
                  <InputText
                    id="catalog-import-ref"
                    value={catalogRef}
                    onChange={(e) => setCatalogRef(e.target.value)}
                    placeholder="main"
                    className="w-full p-inputtext-sm"
                  />
                </div>
              </div>
            </>
          )}

          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setCatalogDialogVisible(false)} />
            <Button
              type="submit"
              size="small"
              icon="pi pi-upload"
              label="Katalog importieren"
              loading={importingCatalog}
            />
          </div>
        </form>
      </Dialog>

      <Dialog
        header="Neue Verarbeitungstätigkeit (Art. 30 DSGVO)"
        visible={createVisible}
        onHide={() => setCreateVisible(false)}
        style={{ width: '90vw', maxWidth: '1200px' }}
        maximizable
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" text onClick={() => setCreateVisible(false)} />
            <Button
              label="Speichern"
              icon="pi pi-check"
              loading={saving}
              disabled={!activityName.trim()}
              onClick={handleSaveRecord}
            />
          </div>
        }
      >
        <div className="p-fluid flex flex-column gap-3 mt-1 text-sm">
          <div className="grid">
            <div className="col-12 md:col-7 field m-0">
              <label className="font-semibold text-xs">Verarbeitungstätigkeit *</label>
              <InputText
                value={activityName}
                onChange={(e) => setActivityName(e.target.value)}
                placeholder="z. B. OIDC-Authentifizierung & Rollenprüfung"
              />
            </div>
            <div className="col-12 md:col-5 field m-0">
              <label className="font-semibold text-xs">Projekt</label>
              <Dropdown
                optionValue="value"
                value={formProjectId}
                options={[
                  { label: 'Global / Übergreifend', value: null },
                  ...projects.map((p) => ({ label: p.name, value: p.id })),
                ]}
                optionLabel="label"
                onChange={(e) => setFormProjectId(e.value ?? null)}
              />
            </div>
          </div>

          <div className="field m-0">
            <label className="font-semibold text-xs">Beschreibung / Zweck</label>
            <InputTextarea
              rows={3}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Welcher fachliche Zweck wird verfolgt?"
            />
          </div>

          <div className="grid">
            <div className="col-12 md:col-6 field m-0">
              <label className="font-semibold text-xs">Datenkategorien (kommagetrennt)</label>
              <InputText
                value={dataCategoriesText}
                onChange={(e) => setDataCategoriesText(e.target.value)}
                placeholder="z. B. Benutzerkennung, E-Mail, Rollen"
              />
            </div>
            <div className="col-12 md:col-6 field m-0">
              <label className="font-semibold text-xs">Verarbeitende Systeme (kommagetrennt)</label>
              <InputText
                value={systemsText}
                onChange={(e) => setSystemsText(e.target.value)}
                placeholder="z. B. OIDC Proxy, PostgreSQL"
              />
            </div>
          </div>

          <div className="grid">
            <div className="col-12 md:col-4 field m-0">
              <label className="font-semibold text-xs">Rechtsgrundlage</label>
              <Dropdown
                value={legalBasis}
                options={[
                  { label: 'Gesetzliche Verpflichtung', value: 'LEGAL_OBLIGATION' },
                  { label: 'Berechtigtes Interesse', value: 'LEGITIMATE_INTEREST' },
                  { label: 'Vertragserfüllung', value: 'CONTRACT' },
                  { label: 'Einwilligung', value: 'CONSENT' },
                ]}
                onChange={(e) => setLegalBasis(e.value)}
              />
            </div>
            <div className="col-12 md:col-4 field m-0">
              <label className="font-semibold text-xs">Betroffene Gruppen</label>
              <InputText
                value={affectedGroups}
                onChange={(e) => setAffectedGroups(e.target.value)}
                placeholder="z. B. Landesbedienstete"
              />
            </div>
            <div className="col-12 md:col-4 field m-0">
              <label className="font-semibold text-xs">Aufbewahrungsfrist</label>
              <InputText
                value={retentionPeriod}
                onChange={(e) => setRetentionPeriod(e.target.value)}
                placeholder="z. B. 90 Tage / 7 Jahre"
              />
            </div>
          </div>

          <div className="field m-0">
            <label className="font-semibold text-xs">Technische &amp; organisatorische Maßnahmen (TOMs)</label>
            <InputText
              value={technicalMeasures}
              onChange={(e) => setTechnicalMeasures(e.target.value)}
              placeholder="z. B. TLS 1.3, RBAC, Audit-Logging"
            />
          </div>
        </div>
      </Dialog>

      <Dialog
        header="CVE / Sicherheitswarnung melden"
        visible={cveVisible}
        onHide={() => setCveVisible(false)}
        style={{ width: '90vw', maxWidth: '1200px' }}
        maximizable
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" text onClick={() => setCveVisible(false)} />
            <Button
              label="Melden"
              icon="pi pi-check"
              loading={savingCve}
              disabled={!cvePackage.trim() || !cveSummary.trim()}
              onClick={handleSaveCve}
            />
          </div>
        }
      >
        <div className="p-fluid flex flex-column gap-3 mt-1 text-sm">
          <div className="grid">
            <div className="col-12 md:col-6 field m-0">
              <label className="font-semibold text-xs">Betroffenes Paket *</label>
              <InputText
                value={cvePackage}
                onChange={(e) => setCvePackage(e.target.value)}
                placeholder="z. B. django, vite, axios"
              />
            </div>
            <div className="col-12 md:col-6 field m-0">
              <label className="font-semibold text-xs">CVE-ID (optional)</label>
              <InputText
                value={cveIdInput}
                onChange={(e) => setCveIdInput(e.target.value)}
                placeholder="z. B. CVE-2025-12345"
              />
            </div>
          </div>

          <div className="grid">
            <div className="col-12 md:col-4 field m-0">
              <label className="font-semibold text-xs">Schweregrad</label>
              <Dropdown
                value={cveSeverity}
                options={[
                  { label: 'CRITICAL', value: 'CRITICAL' },
                  { label: 'HIGH', value: 'HIGH' },
                  { label: 'MEDIUM', value: 'MEDIUM' },
                  { label: 'LOW', value: 'LOW' },
                ]}
                onChange={(e) => setCveSeverity(e.value)}
              />
            </div>
            <div className="col-12 md:col-4 field m-0">
              <label className="font-semibold text-xs">Betroffene Version</label>
              <InputText
                value={cveVulnVer}
                onChange={(e) => setCveVulnVer(e.target.value)}
                placeholder="z. B. < 5.2.1"
              />
            </div>
            <div className="col-12 md:col-4 field m-0">
              <label className="font-semibold text-xs">Gepatchte Version</label>
              <InputText
                value={cvePatchedVer}
                onChange={(e) => setCvePatchedVer(e.target.value)}
                placeholder="z. B. 5.2.1"
              />
            </div>
          </div>

          <div className="field m-0">
            <label className="font-semibold text-xs">Projekt</label>
            <Dropdown
              optionValue="value"
              value={cveProjectId}
              options={[
                { label: 'Global / Übergreifend', value: null },
                ...projects.map((p) => ({ label: p.name, value: p.id })),
              ]}
              optionLabel="label"
              onChange={(e) => setCveProjectId(e.value ?? null)}
            />
          </div>

          <div className="field m-0">
            <label className="font-semibold text-xs">Beschreibung / Auswirkung *</label>
            <InputTextarea
              rows={3}
              value={cveSummary}
              onChange={(e) => setCveSummary(e.target.value)}
              placeholder="Kurze Beschreibung der Sicherheitslücke..."
            />
          </div>

          <div className="flex align-items-center gap-2">
            <Checkbox
              inputId="cveAutoTask"
              checked={cveAutoTask}
              onChange={(e) => setCveAutoTask(Boolean(e.checked))}
            />
            <label htmlFor="cveAutoTask" className="text-xs font-semibold cursor-pointer">
              Automatisch Behebungs-Task im Aufgabenboard anlegen (bei HIGH / CRITICAL)
            </label>
          </div>
        </div>
      </Dialog>

      <Dialog
        header={`CVE ignorieren${ignoreAlertTarget?.cve_id ? ` (${ignoreAlertTarget.cve_id})` : ''}`}
        visible={Boolean(ignoreAlertTarget)}
        onHide={() => setIgnoreAlertTarget(null)}
        style={{ width: '480px', maxWidth: '94vw' }}
        modal
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" text onClick={() => setIgnoreAlertTarget(null)} />
            <Button
              label="Auf Ignoriert setzen"
              icon="pi pi-eye-slash"
              severity="secondary"
              onClick={async () => {
                if (!ignoreAlertTarget) return;
                await api.updateSecurityAlertStatus(ignoreAlertTarget.id, {
                  status: 'DISMISSED',
                  ignore_reason: ignoreReason.trim() || 'Nicht betroffen / Fehlalarm',
                });
                notify.info('CVE ignoriert – wird bei künftigen Builds nicht mehr neu gemeldet.');
                setIgnoreAlertTarget(null);
                loadData();
              }}
            />
          </div>
        }
      >
        <div className="flex flex-column gap-2 pt-1 text-sm">
          <p className="m-0 text-600 text-xs line-height-3">
            Paket: <strong>{ignoreAlertTarget?.package_name}</strong>. Ignorierte CVEs bleiben in
            der Historie (Filter „Ignoriert“), legen bei künftigen CI-Builds aber keinen neuen
            Eintrag und keinen Task mehr an.
          </p>
          <InputTextarea
            rows={3}
            value={ignoreReason}
            onChange={(e) => setIgnoreReason(e.target.value)}
            placeholder="Optionale Begründung (z. B. betroffene Funktion wird nicht verwendet)..."
            className="w-full text-sm"
          />
        </div>
      </Dialog>
    </div>
  );
};
