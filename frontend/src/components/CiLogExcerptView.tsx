import { Message } from 'primereact/message';
import type { CiLogExcerpt, SecretFinding } from '../types';

interface Props {
  excerpt: CiLogExcerpt;
}

function findingLocation(finding: SecretFinding): string {
  return finding.line ? `${finding.file}:${finding.line}` : finding.file;
}

/** Funde des Secret-Scans: Datei, Zeile, Regel, Commit – der Wert bleibt immer maskiert (TW-514). */
export function SecretFindingsTable({ findings }: { findings: SecretFinding[] }) {
  return (
    <ul className="m-0 pl-3 flex flex-column gap-1" data-testid="secret-findings">
      {findings.map((finding) => (
        <li key={`${finding.commit}:${finding.file}:${finding.line ?? ''}:${finding.rule}`}>
          <code className="font-semibold">{findingLocation(finding)}</code>
          {finding.rule && <span className="text-700"> · Regel {finding.rule}</span>}
          <span className="text-700"> · Commit </span>
          <code>{finding.commit7 || finding.commit.slice(0, 7)}</code>
          <span className="text-700"> · Wert </span>
          <code>***</code>
        </li>
      ))}
    </ul>
  );
}

/**
 * Auszug aus dem Log des fehlgeschlagenen CI-Jobs (TW-514): gitleaks-Funde strukturiert,
 * pip-audit/npm audit mit Paket, Version und CVE, sonst die Fehlerzeilen.
 */
export function CiLogExcerptView({ excerpt }: Props) {
  const secrets = excerpt.secret_findings ?? [];
  const audit = excerpt.audit_findings ?? [];
  const lines = excerpt.lines ?? [];

  if (excerpt.kind === 'unavailable') {
    return (
      <div className="text-600" data-testid="ci-log-excerpt">
        Job-Log nicht abrufbar{excerpt.error ? `: ${excerpt.error}` : '.'}
      </div>
    );
  }

  return (
    <div className="flex flex-column gap-1" data-testid="ci-log-excerpt">
      {secrets.length > 0 && (
        <>
          <div className="font-semibold">Secret-Scan (gitleaks): mögliche Zugangsdaten</div>
          <SecretFindingsTable findings={secrets} />
          {excerpt.history_only === true ? (
            <Message
              severity="warn"
              text="Im aktuellen Stand behoben, aber noch in einem früheren Commit des PRs enthalten. Ein weiterer Fix-Commit hilft nicht – Commits des Tasks zusammenfassen und neu pushen."
            />
          ) : (
            <div className="text-700">Abhilfe: Keine Zugangsdaten im Klartext, auch nicht in Tests; Testwerte zur Laufzeit zusammensetzen.</div>
          )}
        </>
      )}
      {audit.length > 0 && (
        <>
          <div className="font-semibold">Sicherheitsaudit: Schwachstellen</div>
          <ul className="m-0 pl-3 flex flex-column gap-1" data-testid="audit-findings">
            {audit.map((finding) => (
              <li key={`${finding.ecosystem}:${finding.package}:${finding.version}:${finding.ids.join(',')}`}>
                <span className="text-700">[{finding.ecosystem}]</span>{' '}
                <code className="font-semibold">{finding.package} {finding.version}</code>{' '}
                <span>{finding.severity}</span>{' '}
                <span>{finding.ids.length > 0 ? finding.ids.join(', ') : 'ohne ID'}</span>
                {finding.fix && <span className="text-700"> · Fix: {finding.fix}</span>}
              </li>
            ))}
          </ul>
        </>
      )}
      {secrets.length === 0 && audit.length === 0 && lines.length > 0 && (
        <>
          <div className="font-semibold">Log-Auszug{excerpt.job ? ` (${excerpt.job})` : ''}</div>
          <pre className="m-0 p-2 border-round surface-100 text-xs overflow-auto" style={{ maxHeight: '14rem', whiteSpace: 'pre-wrap' }}>
            {lines.join('\n')}
          </pre>
        </>
      )}
    </div>
  );
}
