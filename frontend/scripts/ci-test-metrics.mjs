#!/usr/bin/env node
// Meldet Frontend-Testzahlen und Coverage aus der CI an KIKokon (/api/v1/projects/test-metrics).
//
// Die Testzahlen kommen bevorzugt aus dem JSON-Reporter von Vitest (numTotalTests, numPassedTests).
// Die Textausgabe ist nur Rückfallebene (z. B. wenn Vitest abstürzt, bevor der Bericht geschrieben ist):
// Im CI-Container färbt Vitest die Summenzeile ein, daher werden ANSI-Farbcodes vorher entfernt.
//
// Aufruf: node scripts/ci-test-metrics.mjs <vitest-report.json> <vitest-ausgabe.log> [coverage-summary.json]
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';

// Basis-URL der KIKokon-API kommt aus der CI-Umgebung (TW-439), nicht aus dem Code.
const API_BASE = (process.env.KIKOKON_API_URL || 'http://127.0.0.1:8000/api/v1').replace(/\/+$/, '');
const METRICS_URL = `${API_BASE}/projects/test-metrics`;
const PROJECT_ID = '00000000-0000-0000-0000-000000000001';

// eslint-disable-next-line no-control-regex
const ANSI_PATTERN = /\u001b\[[0-9;]*m/g;

/** Testzahlen aus dem JSON-Bericht von Vitest; null, wenn der Bericht fehlt oder unbrauchbar ist. */
export function countsFromVitestJson(report) {
  if (!report || typeof report !== 'object') return null;
  const total = report.numTotalTests;
  const passed = report.numPassedTests;
  if (!Number.isInteger(total) || !Number.isInteger(passed)) return null;
  const failed = Number.isInteger(report.numFailedTests) ? report.numFailedTests : 0;
  return { total, passed, failed };
}

/** Testzahlen aus der Textausgabe („Tests  2 failed | 490 passed | 3 skipped (495)“), auch mit Farbcodes. */
export function countsFromVitestLog(text) {
  if (typeof text !== 'string') return null;
  const plain = text.replace(ANSI_PATTERN, '');
  const line = plain.split(/\r?\n/).find((l) => /^\s*Tests\s+.*\(\d+\)\s*$/.test(l));
  if (!line) return null;
  const pick = (label) => {
    const m = line.match(new RegExp(`(\\d+)\\s+${label}\\b`));
    return m ? parseInt(m[1], 10) : 0;
  };
  return {
    total: parseInt(line.match(/\((\d+)\)\s*$/)[1], 10),
    passed: pick('passed'),
    failed: pick('failed'),
  };
}

function readJson(path) {
  try {
    return JSON.parse(fs.readFileSync(path, 'utf8'));
  } catch {
    return null;
  }
}

function readText(path) {
  try {
    return fs.readFileSync(path, 'utf8');
  } catch {
    return null;
  }
}

/** Baut den Meldeinhalt; ohne auswertbare Zahlen wie bisher 0/0, damit der Ausfall sichtbar bleibt. */
export function buildPayload({ report, log, coverageSummary, commitSha }) {
  const counts = countsFromVitestJson(report) ?? countsFromVitestLog(log) ?? { total: 0, passed: 0, failed: 0 };
  let coverage = null;
  try {
    coverage = coverageSummary.total.lines.pct;
  } catch {
    coverage = null;
  }
  return {
    project_id: PROJECT_ID,
    frontend_tests_total: counts.total,
    frontend_tests_passed: counts.passed,
    frontend_coverage_percent: coverage,
    commit_sha: commitSha || '',
  };
}

async function main(argv) {
  const [reportPath, logPath, coveragePath = 'coverage/coverage-summary.json'] = argv;
  const payload = buildPayload({
    report: reportPath ? readJson(reportPath) : null,
    log: logPath ? readText(logPath) : null,
    coverageSummary: readJson(coveragePath),
    commitSha: process.env.GITHUB_SHA,
  });
  console.log(
    `Frontend-Tests an KIKokon: ${payload.frontend_tests_passed}/${payload.frontend_tests_total} bestanden, ` +
      `Coverage ${payload.frontend_coverage_percent ?? '–'} %`,
  );
  try {
    await fetch(METRICS_URL, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Webhook-Secret': process.env.WEBHOOK_SECRET || '',
      },
      body: JSON.stringify(payload),
    });
  } catch {
    // Meldung ist best effort und darf den CI-Job nicht scheitern lassen (wie bisher).
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === fs.realpathSync(process.argv[1])) {
  await main(process.argv.slice(2));
}
