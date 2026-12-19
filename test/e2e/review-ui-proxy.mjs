// Serve a freshly built web bundle and forward the API to a fixture server.
// This keeps the review journeys from touching the embedded asset directory
// that the main coordinator (run.sh) owns. Loopback only; test use only.
import { createReadStream, existsSync, statSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';

const [port, upstreamPort, dist] = [Number(process.argv[2]), Number(process.argv[3]), path.resolve(process.argv[4] || '')];
if (!port || !upstreamPort || !existsSync(path.join(dist, 'index.html'))) {
  console.error('usage: review-ui-proxy.mjs <port> <upstream-port> <dist>');
  process.exit(64);
}
const types = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.json': 'application/json', '.webmanifest': 'application/manifest+json', '.woff2': 'font/woff2',
  '.woff': 'font/woff'
};
const upstream = (pathname) => pathname.startsWith('/api/') || ['/readyz', '/healthz', '/livez'].includes(pathname);

http.createServer((req, res) => {
  const { pathname } = new URL(req.url, 'http://loopback');
  if (upstream(pathname)) {
    const forward = http.request({ host: '127.0.0.1', port: upstreamPort, method: req.method, path: req.url, headers: req.headers },
      (reply) => {
        res.writeHead(reply.statusCode || 502, reply.headers);
        reply.pipe(res);
      });
    forward.on('error', () => {
      if (!res.headersSent) res.writeHead(502);
      res.end();
    });
    req.pipe(forward);
    return;
  }
  const candidate = path.join(dist, path.normalize(decodeURIComponent(pathname)));
  const inside = candidate.startsWith(dist + path.sep) && existsSync(candidate) && statSync(candidate).isFile();
  const file = inside ? candidate : path.join(dist, 'index.html');
  res.writeHead(200, { 'Content-Type': types[path.extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
  createReadStream(file).pipe(res);
}).listen(port, '127.0.0.1');
