import { useEffect, useMemo, useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { DataTable } from 'primereact/datatable';
import { Column } from 'primereact/column';
import { Dropdown } from 'primereact/dropdown';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { InputText } from 'primereact/inputtext';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { SbomComponent, SbomComponentList, SbomOwnerKind, SbomSeverity } from '../types';
import { formatDateTime } from '../utils/dateTime';
import {
  SBOM_SEVERITY_LABELS,
  type SbomSeverityFilter,
  filterSbomComponents,
  sbomDownloadFilename,
  sbomLicenseIssueReason,
  sbomLicenseLabel,
  sbomLicenseOptions,
  sortSbomComponents,
} from '../utils/sbomComponents';

interface SbomComponentsDialogProps {
  visible: boolean;
  onHide: () => void;
  kind: SbomOwnerKind;
  ownerId: string;
  ownerName: string;
  /** Beim Öffnen nur Komponenten mit Lizenz-Hinweis zeigen */
  licenseIssuesOnly?: boolean;
}

const SEVERITY_TAG: Record<SbomSeverity, 'danger' | 'warning' | 'info' | 'secondary'> = {
  CRITICAL: 'danger',
  HIGH: 'danger',
  MEDIUM: 'warning',
  LOW: 'info',
  UNKNOWN: 'secondary',
};

const SEVERITY_OPTIONS: { label: string; value: SbomSeverityFilter }[] = [
  { label: 'Alle Schweregrade', value: '' },
  { label: 'Mit CVE', value: 'ANY' },
  { label: 'Kritisch', value: 'CRITICAL' },
  { label: 'Hoch', value: 'HIGH' },
  { label: 'Mittel', value: 'MEDIUM' },
  { label: 'Niedrig', value: 'LOW' },
  { label: 'Ohne CVE', value: 'NONE' },
];

/** TW-470: SBOM-Komponentenliste mit Suche, Lizenz-/Schweregrad-Filter und Download der SBOM-Datei. */
export default function SbomComponentsDialog({
  visible,
  onHide,
  kind,
  ownerId,
  ownerName,
  licenseIssuesOnly = false,
}: SbomComponentsDialogProps) {
  const notify = useNotify();
  const [data, setData] = useState<SbomComponentList | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [license, setLicense] = useState('');
  const [severity, setSeverity] = useState<SbomSeverityFilter>('');
  const [onlyIssues, setOnlyIssues] = useState(licenseIssuesOnly);
  const [downloading, setDownloading] = useState(false);

  // Jedes Öffnen beginnt mit dem Filter des gewählten Wegs
  useEffect(() => {
    if (visible) setOnlyIssues(licenseIssuesOnly);
  }, [visible, licenseIssuesOnly, ownerId]);

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    setLoading(true);
    setError('');
    api
      .getSbomComponents(kind, ownerId)
      .then((result) => {
        if (!cancelled) setData(result);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setData(null);
          setError(err instanceof Error ? err.message : 'SBOM-Komponentenliste konnte nicht geladen werden.');
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [visible, kind, ownerId]);

  const components = useMemo(() => sortSbomComponents(data?.components ?? []), [data]);
  const licenseOptions = useMemo(
    () => [{ label: 'Alle Lizenzen', value: '' }, ...sbomLicenseOptions(components).map((l) => ({ label: l, value: l }))],
    [components],
  );
  const filtered = useMemo(
    () => filterSbomComponents(components, { search, license, severity, onlyLicenseIssues: onlyIssues }),
    [components, search, license, severity, onlyIssues],
  );

  const handleDownload = async () => {
    setDownloading(true);
    try {
      const text = await api.downloadSbom(kind, ownerId);
      const blob = new Blob([text], { type: 'application/vnd.cyclonedx+json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = sbomDownloadFilename(data?.owner_name || ownerName, data?.commit_sha || '');
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'SBOM-Datei konnte nicht geladen werden.');
    } finally {
      setDownloading(false);
    }
  };

  const licenseBody = (c: SbomComponent) => (
    <span className={c.license_issue ? 'text-orange-700 font-semibold' : undefined}>
      {c.license_issue && <i className="pi pi-exclamation-triangle mr-1" aria-hidden="true" />}
      {sbomLicenseLabel(c)}
      {c.license_issue && <span className="block text-xs font-normal">Hinweis: {sbomLicenseIssueReason(c)}</span>}
    </span>
  );

  const cveBody = (c: SbomComponent) =>
    c.vulnerabilities.length === 0 ? (
      <span className="text-500">–</span>
    ) : (
      <div className="flex flex-wrap gap-1">
        {c.vulnerabilities.map((v) => (
          <Tag
            key={v.id}
            value={`${v.id} · ${SBOM_SEVERITY_LABELS[v.severity] ?? v.severity}`}
            severity={SEVERITY_TAG[v.severity] ?? 'secondary'}
            className="text-xs"
          />
        ))}
      </div>
    );

  return (
    <Dialog
      header={`SBOM-Komponenten: ${data?.owner_name || ownerName}`}
      visible={visible}
      onHide={onHide}
      style={{ width: 'min(1100px, 96vw)' }}
      maximizable
      modal
    >
      {error ? (
        <Message severity="warn" text={error} className="w-full" />
      ) : (
        <div className="flex flex-column gap-2" data-testid="sbom-components-dialog">
          <div className="flex flex-wrap align-items-center gap-2 text-xs text-600">
            {data?.commit_sha && (
              <span>
                Commit <code>{data.commit_sha.slice(0, 7)}</code>
              </span>
            )}
            {data?.updated_at && <span>Stand {formatDateTime(data.updated_at)}</span>}
            {data?.scanner && <span>Scanner {data.scanner}</span>}
            {data?.sbom_format && <span>{data.sbom_format}</span>}
          </div>
          <div className="flex flex-wrap align-items-center gap-2">
            <IconField iconPosition="left" className="flex-1 min-w-15rem">
              <InputIcon className="pi pi-search" />
              <InputText
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="z. B. react, MIT oder CVE-2026-1234"
                aria-label="SBOM-Komponenten durchsuchen"
                className="w-full p-inputtext-sm"
              />
            </IconField>
            <Dropdown
              value={license}
              options={licenseOptions}
              optionLabel="label"
              optionValue="value"
              onChange={(e) => setLicense(e.value ?? '')}
              aria-label="Nach Lizenz filtern"
              className="p-inputtext-sm"
              filter={licenseOptions.length > 10}
            />
            <Dropdown
              value={severity}
              options={SEVERITY_OPTIONS}
              optionLabel="label"
              optionValue="value"
              onChange={(e) => setSeverity((e.value ?? '') as SbomSeverityFilter)}
              aria-label="Nach Schweregrad filtern"
              className="p-inputtext-sm"
            />
            <div className="flex align-items-center gap-2">
              <Checkbox inputId="sbom-only-issues" checked={onlyIssues} onChange={(e) => setOnlyIssues(Boolean(e.checked))} />
              <label htmlFor="sbom-only-issues" className="text-sm">
                Nur Lizenz-Hinweise
              </label>
            </div>
            <Button
              label="SBOM herunterladen"
              icon="pi pi-download"
              size="small"
              outlined
              loading={downloading}
              disabled={!data}
              onClick={handleDownload}
            />
          </div>
          <div className="text-xs text-600" data-testid="sbom-components-count">
            {filtered.length} von {components.length} Komponenten
          </div>
          <DataTable
            value={filtered}
            loading={loading}
            size="small"
            stripedRows
            scrollable
            scrollHeight="55vh"
            paginator={filtered.length > 100}
            rows={100}
            emptyMessage="Keine passenden Komponenten."
          >
            <Column field="name" header="Name" style={{ minWidth: '14rem' }} />
            <Column field="version" header="Version" />
            <Column field="type" header="Typ" />
            <Column header="Lizenz" body={licenseBody} />
            <Column header="CVEs" body={cveBody} style={{ minWidth: '14rem' }} />
          </DataTable>
        </div>
      )}
    </Dialog>
  );
}
