import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { CiLogExcerpt } from '../types';
import { CiLogExcerptView } from './CiLogExcerptView';

const excerpt: CiLogExcerpt = {
  kind: 'tests',
  job: 'Backend',
  secret_findings: [],
  audit_findings: [],
  failed_tests: ['test_datei (beispiel.DateiTests.test_datei)'],
  lines: ["KeyError: 'TMPDIR'"],
  history_only: null,
  error: '',
};

describe('CiLogExcerptView', () => {
  it('zeigt die gescheiterten Tests und den Auszug', () => {
    render(<CiLogExcerptView excerpt={excerpt} />);
    expect(screen.getByTestId('failed-tests')).toHaveTextContent('test_datei (beispiel.DateiTests.test_datei)');
    expect(screen.getByText("KeyError: 'TMPDIR'")).toBeInTheDocument();
  });

  it('kommt mit älteren Auszügen ohne Testnamen zurecht', () => {
    render(<CiLogExcerptView excerpt={{ ...excerpt, kind: 'generic', failed_tests: undefined }} />);
    expect(screen.queryByTestId('failed-tests')).toBeNull();
    expect(screen.getByText('Log-Auszug (Backend)')).toBeInTheDocument();
  });

  it('bricht lange Dateipfade in Secret-, Export- und Audit-Funden um', () => {
    const longFile = 'backend/apps/projects/services/sehr_langer_modulname_ohne_leerzeichen/checker.py';
    render(
      <CiLogExcerptView
        excerpt={{
          ...excerpt,
          kind: 'secret_scan',
          secret_findings: [{ file: longFile, line: 42, rule: 'generic-token', commit: 'abcdef1234567', commit7: 'abcdef1', value: '***' }],
          public_findings: [{ file: longFile, line: 17 }],
          audit_findings: [{ ecosystem: 'npm', package: 'beispiel-paket-ohne-leerzeichen', version: '1.2.3', severity: 'high', ids: ['CVE-2026-0001'], fix: '1.2.4' }],
          failed_tests: [],
          lines: [],
        }}
      />,
    );

    expect(screen.getByText(`${longFile}:42`).closest('li')).toHaveStyle({ overflowWrap: 'anywhere' });
    expect(screen.getByText(`${longFile}:17`).closest('li')).toHaveStyle({ overflowWrap: 'anywhere' });
    expect(screen.getByText('beispiel-paket-ohne-leerzeichen 1.2.3').closest('li')).toHaveStyle({ overflowWrap: 'anywhere' });
  });
});
