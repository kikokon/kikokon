import { pathToFileURL } from 'node:url';
import { setTimeout as sleep } from 'node:timers/promises';

function buildPayload(kind) {
  const env = process.env;
  const hotfix = kind === 'hotfix';
  const label = hotfix ? 'Hotfix' : 'Staging';
  const payload = {
    commit_sha: env.COMMIT_SHA,
    commit_message: 'Forgejo Worker-Build (' + label + ')',
    self_build: true,
    branch: env.BRANCH_NAME,
    workflow_name: 'Forgejo Actions (' + label + ')',
    status: 'SUCCESS',
    deployed_to_pi: false,
    run_url: env.RUN_URL,
  };
  if (kind === 'failure') {
    const jobs = [
      ['main-head', env.RES_MAIN_HEAD],
      ['backend-tests', env.RES_BACKEND],
      ['frontend-tests', env.RES_FRONTEND],
      ['security-audit', env.RES_AUDIT],
      ['build-and-push', env.RES_BUILD],
    ];
    payload.failed_job = jobs.filter(([, result]) => result === 'failure').map(([name]) => name).join(', ') || 'ci-cd';
    payload.commit_message = 'Forgejo Worker-Build fehlgeschlagen (' + payload.failed_job + ')';
    payload.status = 'FAILURE';
  } else {
    payload.image_tag = env.IMAGE_PREFIX + '/kikokon-backend:' + (hotfix ? env.HOTFIX_TAG : 'staging');
  }
  return payload;
}

export async function sendBuild(kind, pause = sleep) {
  const body = JSON.stringify(buildPayload(kind));
  const deadline = performance.now() + 120_000;
  for (let attempt = 1; attempt <= 5; attempt++) {
    const start = performance.now();
    const timestamp = new Date().toISOString();
    let result;
    let retry;
    try {
      const response = await fetch(process.env.KIKOKON_API_URL + '/cicd/webhook', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Webhook-Secret': process.env.WEBHOOK_SECRET || '',
        },
        body,
        redirect: 'error',
        signal: AbortSignal.timeout(Math.min(10_000, Math.max(1, Math.floor(deadline - start)))),
      });
      result = 'HTTP ' + response.status;
      retry = response.status >= 500 && response.status < 600;
      if (response.ok) return 0;
    } catch (error) {
      // Nur feste Kategorien ausgeben. Fehlermeldungen können URLs oder Header enthalten.
      const timeout = error.name === 'TimeoutError' || error.name === 'AbortError' ||
        error.cause?.code === 'UND_ERR_CONNECT_TIMEOUT';
      result = timeout ? 'Zeitüberschreitung' : 'Verbindungsfehler';
      retry = true;
    } finally {
      console.error(timestamp, 'Build-Meldung', attempt, 'Dauer', Math.round(performance.now() - start), 'ms', result);
    }
    const delay = 2000 * 2 ** (attempt - 1);
    if (!retry || attempt === 5 || performance.now() + delay >= deadline) break;
    await pause(delay);
    if (performance.now() >= deadline) break;
  }
  console.error('::error::Build-Meldung an KIKokon endgültig fehlgeschlagen.');
  return 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = await sendBuild(process.argv[2]);
}
