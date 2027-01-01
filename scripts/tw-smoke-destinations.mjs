import http from 'node:http';
import net from 'node:net';

export function smokeAllowedHosts() {
  const hosts = (process.env.TW_SMOKE_ALLOWED_HOSTS || '').split(',').map((host) => host.trim().toLowerCase()).filter(Boolean);
  if (hosts.some((host) => !/^[a-z0-9.:-]+$/.test(host))) {
    throw new Error('Ungültiger Eintrag in TW_SMOKE_ALLOWED_HOSTS.');
  }
  if (!hosts.length && process.env.FORGEJO_BASE_URL?.trim()) {
    const raw = process.env.FORGEJO_BASE_URL.trim();
    if (!/^(https?|ssh):\/\/[^/?#]+/.test(raw) || /[\s\x00-\x1f\x7f\\]/.test(raw)) throw new Error('Ungültige FORGEJO_BASE_URL.');
    const url = new URL(raw);
    const host = url.hostname.replace(/^\[|\]$/g, '').toLowerCase();
    if (!/^[a-z0-9.:-]+$/.test(host) || url.port === '0') throw new Error('Ungültige FORGEJO_BASE_URL.');
    hosts.push(host);
  }
  return new Set(hosts);
}

// Hosts, die der APEX-Smoke-Test ausnahmsweise über http prüfen darf (nur zusammen mit TW_SMOKE_ALLOWED_HOSTS).
export function smokeHttpHosts(allowedHosts) {
  const hosts = (process.env.TW_SMOKE_HTTP_HOSTS || '').split(',').map((host) => host.trim().toLowerCase()).filter(Boolean);
  if (hosts.some((host) => !/^[a-z0-9.:-]+$/.test(host))) throw new Error('Ungültiger Eintrag in TW_SMOKE_HTTP_HOSTS.');
  return new Set(hosts.filter((host) => allowedHosts.has(host)));
}

// Chromium's request routing only intercepts the first URL of a redirect chain.
// A local forward proxy also checks each subsequent HTTP request and HTTPS tunnel.
export function allowedDestination(raw, allowedHosts, httpsOnly = false) {
  if (typeof raw !== 'string' || /[\s\x00-\x1f\x7f\\]/.test(raw) || !/^https?:\/\/[^/?#@]+(?:[/?#]|$)/.test(raw)) {
    throw new Error('Ungültige Ziel-URL des Smoke-Tests.');
  }
  const url = new URL(raw);
  const host = url.hostname.replace(/^\[|\]$/g, '');
  // httpsOnly: true = nur https; ein Set = nur https, außer für die darin genannten Hosts (TW_SMOKE_HTTP_HOSTS)
  const httpAllowed = httpsOnly instanceof Set ? httpsOnly.has(host.toLowerCase()) : !httpsOnly;
  const schemeOk = url.protocol === 'https:' || (url.protocol === 'http:' && httpAllowed);
  if (!schemeOk || url.username || url.password || url.port === '0' || !allowedHosts.has(host)) {
    throw new Error('Ziel-Host des Smoke-Tests ist auf dem Worker nicht freigegeben.');
  }
  return url;
}

export async function startProxy(allowedHosts, onBlocked, httpsOnly = false) {
  const sockets = new Set();
  const track = (socket) => {
    sockets.add(socket);
    socket.on('close', () => sockets.delete(socket));
    socket.on('error', () => socket.destroy());
  };
  const server = http.createServer((request, response) => {
    let target;
    try {
      target = allowedDestination(request.url, allowedHosts, httpsOnly);
      if (target.protocol !== 'http:') throw new Error('Ungültige HTTP-Proxy-Anfrage.');
    } catch (err) {
      response.writeHead(403).end();
      onBlocked(err);
      return;
    }
    const upstream = http.request(target, {
      method: request.method, headers: { ...request.headers, host: target.host }, agent: false,
    }, (incoming) => {
      response.writeHead(incoming.statusCode, incoming.headers);
      incoming.pipe(response);
    });
    upstream.on('socket', track);
    upstream.on('error', () => response.destroy());
    request.on('aborted', () => upstream.destroy());
    request.pipe(upstream);
  });
  server.on('connection', track);
  server.on('connect', (request, socket, head) => {
    let target;
    try {
      target = allowedDestination(`https://${request.url}`, allowedHosts, httpsOnly);
      if (target.pathname !== '/' || target.search || target.hash) throw new Error('Ungültiges HTTPS-Proxy-Ziel.');
    } catch (err) {
      socket.end('HTTP/1.1 403 Forbidden\r\n\r\n');
      onBlocked(err);
      return;
    }
    const upstream = net.connect(Number(target.port || 443), target.hostname.replace(/^\[|\]$/g, ''));
    track(upstream);
    upstream.on('error', () => socket.destroy());
    socket.on('close', () => upstream.destroy());
    upstream.once('connect', () => {
      socket.write('HTTP/1.1 200 Connection Established\r\n\r\n');
      if (head.length) upstream.write(head);
      socket.pipe(upstream).pipe(socket);
    });
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  return {
    url: `http://127.0.0.1:${server.address().port}`,
    close: () => {
      for (const socket of sockets) socket.destroy();
      server.close();
    },
  };
}

