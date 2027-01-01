import { spawn } from 'node:child_process';
import { appendFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';

function isPushFailure(line) {
  return /failed to push/i.test(line);
}

function buildx(args, input) {
  return new Promise(resolve => {
    const child = spawn('docker', ['buildx', 'build', '--progress=plain', ...args]);
    let output = '';
    const pushes = [];
    for (const stream of [child.stdout, child.stderr]) {
      let partial = '';
      stream.setEncoding('utf8');
      stream.on('data', chunk => {
        process.stderr.write(chunk);
        output = (output + chunk).slice(-65536);
        // Push-Fehler auch vor langen BuildKit-Ausgaben und über Chunk-Grenzen hinweg erfassen.
        const lines = (partial + chunk).split('\n');
        partial = lines.pop();
        pushes.push(...lines.filter(isPushFailure));
      });
      stream.on('end', () => {
        if (isPushFailure(partial)) pushes.push(partial);
      });
    }
    child.stdin.on('error', () => {});
    child.stdin.end(input);
    child.on('error', () => resolve({code: 1, output: 'Buildx konnte nicht gestartet werden'}));
    child.on('close', code => resolve({code, output, pushes}));
  });
}

// Hängt die Anmeldung im BuildKit-Dienst fest, scheitert dort auch jeder weitere Versuch.
// Nach dem Anhalten startet buildx den Dienst beim nächsten Bau neu, sein Cache bleibt erhalten.
function stopBuilder() {
  return new Promise(resolve => {
    const child = spawn('docker', ['buildx', 'stop'], {stdio: ['ignore', 'inherit', 'inherit'], timeout: 60000});
    child.on('error', () => resolve(1));
    child.on('close', code => resolve(code ?? 1));
  });
}

async function beforeRetry(reason, pause, stop) {
  if (reason === 'Zeitüberschreitung') {
    console.log('BuildKit neu starten', (await stop()) ? 'fehlgeschlagen' : 'erledigt');
  }
  await pause(5000);
}

function registryError(message) {
  if (/\b(401|403|unauthorized|forbidden|denied)\b/i.test(message)) return 'Anmeldung abgelehnt';
  if (/deadline\s*exceeded|timed?\s*out|timeout/i.test(message)) return 'Zeitüberschreitung';
  if (/connection (?:refused|reset|aborted)|network is unreachable|no route to host|no such host|unexpected EOF|broken pipe|temporary failure in name resolution/i.test(message)) {
    return 'Verbindungsfehler';
  }
  const serverError = message.match(/(?:HTTP\s+|status(?: code)?[: ]+|response(?: from [^\s]+)?:\s*|:\s*)(5\d\d)\b/i);
  if (serverError) return 'HTTP ' + serverError[1];
  return '';
}

function options(flag, value) {
  return (value || '').split('\n').filter(Boolean).flatMap(line => [flag, line]);
}

function logAttempt(step, attempt, start, reason) {
  console.log(new Date().toISOString(), step, attempt, 'Dauer', Math.round(performance.now() - start), 'ms', reason);
}

async function loadCache(build, pause, stop) {
  const sources = options('--cache-from', process.env.CACHE_FROM);
  if (!sources.length) return [];
  // BuildKit kann einen fehlgeschlagenen Cache-Import mit Exit-Code 0 quittieren.
  // Vor dem teuren Bau nur die Manifeste laden, ohne Image-Export oder Push.
  const probe = [...sources, '--output=type=cacheonly', '--file', '-', '.'];
  for (let attempt = 1; attempt <= 2; attempt++) {
    const start = performance.now();
    const {code, output} = await build(probe, 'FROM scratch\nCOPY scripts/ci_build_image.mjs /probe\n');
    const errors = output.split('\n').filter(line => /ERROR:|failed to configure registry cache importer/i.test(line));
    if (!code && !errors.length) return sources;
    const reason = registryError(errors.join('\n') || output);
    logAttempt('Cache-Import', attempt, start, reason || 'Cache nicht verfügbar');
    if (!reason || reason === 'Anmeldung abgelehnt' || attempt === 2) break;
    await beforeRetry(reason, pause, stop);
  }
  return [];
}

export async function buildImage(build = buildx, pause = sleep, stop = stopBuilder) {
  const env = process.env;
  const cache = env.CACHE_READY === undefined
    ? await loadCache(build, pause, stop)
    : options('--cache-from', env.CACHE_READY === 'true' ? env.CACHE_FROM : '');
  const args = [
    '--platform', env.PLATFORMS, '--file', env.DOCKERFILE,
    ...options('--build-context', env.BUILD_CONTEXTS),
    ...options('--build-arg', env.BUILD_ARGS),
    ...cache,
  ];
  const push = [...args, ...options('--tag', env.TAGS), '--push', env.BUILD_CONTEXT];
  console.log('Image-Bau', cache.length ? 'mit Cache' : 'ohne Cache');
  for (let attempt = 1; attempt <= 2; attempt++) {
    const start = performance.now();
    const {code, output, pushes = output.split('\n').filter(isPushFailure)} = await build(push);
    if (code === 0) break;
    const reason = registryError(pushes.join('\n'));
    logAttempt('Image-Bau', attempt, start, reason || 'Bau oder Push fehlgeschlagen');
    if (!reason || reason === 'Anmeldung abgelehnt' || attempt === 2) return 1;
    await beforeRetry(reason, pause, stop);
  }
  // Erst nach dem Push und ohne eigenen Fehlschlag: Das Image liegt schon in der Registry.
  const cacheTo = options('--cache-to', env.CACHE_TO);
  if (cacheTo.length) {
    const start = performance.now();
    const {code, output} = await build([...args, ...cacheTo, '--output=type=cacheonly', env.BUILD_CONTEXT]);
    const failed = code || /ERROR:/.test(output);
    logAttempt('Cache-Export', 1, start, failed ? registryError(output) || 'fehlgeschlagen' : 'erledigt');
  }
  return 0;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (process.argv[2] === 'cache') {
    const sources = await loadCache(buildx, sleep, stopBuilder);
    appendFileSync(process.env.GITHUB_OUTPUT, 'ready=' + Boolean(sources.length) + '\n');
    console.log('Backend-Doctor', sources.length ? 'mit Cache' : 'ohne Cache');
  } else {
    process.exitCode = await buildImage();
  }
}
