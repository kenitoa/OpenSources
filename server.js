import { createReadStream } from 'node:fs';
import { stat } from 'node:fs/promises';
import { createServer } from 'node:http';
import { extname } from 'node:path';
import { pipeline } from 'node:stream/promises';

const root = new URL('./web/', import.meta.url);
const port = Number(process.env.PORT || 4173);
const contentTypes = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.wasm': 'application/wasm',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.txt': 'text/plain; charset=utf-8',
  '.task': 'application/octet-stream',
  '.tflite': 'application/octet-stream',
};

const server = createServer(async (request, response) => {
  const path = request.url.split('?')[0];
  const file = path === '/' ? 'index.html' : path.slice(1);
  const type = contentTypes[extname(file)];
  if (!['GET', 'HEAD'].includes(request.method) || !type || !/^[\w.-]+(?:\/[\w.-]+)*$/.test(file) || file.includes('..')) {
    response.writeHead(404).end();
    return;
  }

  try {
    const url = new URL(file, root);
    const info = await stat(url);
    const etag = '"' + info.size + '-' + Math.floor(info.mtimeMs) + '"';
    response.setHeader('Content-Security-Policy', "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; media-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'");
    response.setHeader('Permissions-Policy', 'camera=(self), microphone=(self)');
    response.setHeader('X-Content-Type-Options', 'nosniff');
    response.setHeader('Cache-Control', 'no-cache');
    response.setHeader('ETag', etag);
    if (request.headers['if-none-match'] === etag) {
      response.writeHead(304).end();
      return;
    }
    response.writeHead(200, { 'Content-Type': type, 'Content-Length': info.size });
    if (request.method === 'HEAD') response.end();
    else await pipeline(createReadStream(url), response);
  } catch (error) {
    if (!response.headersSent) response.writeHead(error.code === 'ENOENT' ? 404 : 500).end();
  }
});

server.listen(port, '127.0.0.1', () => {
  console.log('Motion Camera  http://127.0.0.1:' + port);
});
