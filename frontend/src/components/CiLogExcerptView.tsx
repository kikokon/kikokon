import { Message } from 'primereact/message';
import type { CiLogExcerpt, PublicFinding, SecretFinding } from '../types';

interface Props {
  excerpt: CiLogExcerpt;
}

function findingLocation(finding: SecretFinding): string {
  return finding.line ? `${finding.file}:${finding.line}` : finding.file;
}

function publicFindingLocation(finding: PublicFinding): string {
  return finding.line ? `${finding.file}:${finding.line}` : `${finding.file} (Dateipfad)`;
}

/** Funde des Secret-Scans: Datei, Zeile, Regel, Commit – der Wert bleibt immer maskiert (TW-514). */
export function SecretFindingsTable({ findings }: { findings: SecretFinding[] }) {
  return (
    <ul className="m-0 pl-3 flex flex-column gap-1" data-testid="secret-findings">
      {findings.map((finding) => (
        <li key={`${finding.commit}:${finding.file}:${finding.line ?? ''}:${finding.rule}`} style={{ overflowWrap: 'anywhere' }}>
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
  const publicFindings = excerpt.public_findings ?? [];
  const audit = excerpt.audit_findings ?? [];
  const failedTests = excerpt.failed_tests ?? [];
  const lines = excerpt.lines ?? [];

  if (excerpt.kind === 'unavailable') {
    return (
      <div className="text-600" data-testid="ci-log-excerpt" style={{ overflowWrap: 'anywhere' }}>
        Job-Log nicht abrufbar{excerpt.error ? `: ${excerpt.error}` : '.'}
      </div>
    );
  }

  return (
    <div className="flex flex-column gap-1 min-w-0" data-testid="ci-log-excerpt">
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
      {publicFindings.length > 0 && (
        <>
          <div className="font-semibold">Export-Scan: private Bezüge</div>
          <ul className="m-0 pl-3 flex flex-column gap-1" data-testid="public-findings">
            {publicFindings.map((finding) => (
              <li key={`${finding.file}:${finding.line ?? 'path'}`} style={{ overflowWrap: 'anywhere' }}>
                <code className="font-semibold">{publicFindingLocation(finding)}</code>
              </li>
            ))}
          </ul>
          <div className="text-700">
            Abhilfe: Keine echten Personen-, Konto-, Firmen- oder Ortsnamen, keine Heimnetz-Adressen und keine lokalen
            Pfade; stattdessen neutrale Testwerte (z. B. po-test, example.org).
          </div>
        </>
      )}
      {audit.length > 0 && (
        <>
          <div className="font-semibold">Sicherheitsaudit: Schwachstellen</div>
          <ul className="m-0 pl-3 flex flex-column gap-1" data-testid="audit-findings">
            {audit.map((finding) => (
              <li key={`${finding.ecosystem}:${finding.package}:${finding.version}:${finding.ids.join(',')}`} style={{ overflowWrap: 'anywhere' }}>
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
      {failedTests.length > 0 && (
        <>
          <div className="font-semibold">Gescheiterte Tests</div>
          <ul className="m-0 pl-3 flex flex-column gap-1" data-testid="failed-tests">
            {failedTests.map((name) => (
              <li key={name} style={{ overflowWrap: 'anywhere' }}><code>{name}</code></li>
            ))}
          </ul>
        </>
      )}
      {secrets.length === 0 && publicFindings.length === 0 && audit.length === 0 && lines.length > 0 && (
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
