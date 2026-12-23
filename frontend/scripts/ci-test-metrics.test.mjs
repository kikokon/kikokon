import { describe, expect, it } from 'vitest';
import { buildPayload, countsFromVitestJson, countsFromVitestLog } from './ci-test-metrics.mjs';

// Echte Summenzeile aus dem CI-Container (CI gesetzt → Vitest färbt ein)
const COLORED_LOG =
  ' \u001b[2m Test Files \u001b[22m \u001b[1m\u001b[32m95 passed\u001b[39m\u001b[22m\u001b[90m (95)\u001b[39m\n' +
  '\u001b[2m      Tests \u001b[22m \u001b[1m\u001b[32m515 passed\u001b[39m\u001b[22m\u001b[90m (515)\u001b[39m\n';

describe('ci-test-metrics', () => {
  it('liest die Zahlen aus dem JSON-Reporter von Vitest', () => {
    expect(countsFromVitestJson({ numTotalTests: 492, numPassedTests: 488, numFailedTests: 2, numPendingTests: 2 }))
      .toEqual({ total: 492, passed: 488, failed: 2 });
    expect(countsFromVitestJson(null)).toBeNull();
    expect(countsFromVitestJson({})).toBeNull();
  });

  it('liest die farbige Textausgabe aus dem CI-Container', () => {
    expect(countsFromVitestLog(COLORED_LOG)).toEqual({ total: 515, passed: 515, failed: 0 });
  });

  it('versteht übersprungene und fehlgeschlagene Tests in der Textausgabe', () => {
    expect(countsFromVitestLog('      Tests  490 passed | 2 skipped (492)\n')).toEqual({ total: 492, passed: 490, failed: 0 });
    expect(countsFromVitestLog('      Tests  3 failed | 487 passed | 1 skipped | 1 todo (492)\n'))
      .toEqual({ total: 492, passed: 487, failed: 3 });
    expect(countsFromVitestLog('keine Summenzeile')).toBeNull();
  });

  it('bevorzugt den JSON-Bericht und lässt die Coverage unverändert', () => {
    const payload = buildPayload({
      report: { numTotalTests: 515, numPassedTests: 514, numFailedTests: 1 },
      log: 'Tests  1 passed (1)',
      coverageSummary: { total: { lines: { pct: 54.5 } } },
      commitSha: 'abc123',
    });
    expect(payload).toMatchObject({
      frontend_tests_total: 515,
      frontend_tests_passed: 514,
      frontend_coverage_percent: 54.5,
      commit_sha: 'abc123',
    });
  });

  it('meldet ohne auswertbare Zahlen wie bisher 0/0 und ohne Coverage null', () => {
    expect(buildPayload({ report: null, log: null, coverageSummary: null, commitSha: undefined })).toMatchObject({
      frontend_tests_total: 0,
      frontend_tests_passed: 0,
      frontend_coverage_percent: null,
      commit_sha: '',
    });
  });
});
