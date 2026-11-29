#!/usr/bin/env node
import { createServer } from 'node:http';
import { createReadStream, existsSync } from 'node:fs';
import { stat } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const project = path.resolve(here, '../../../..');
const lintel = path.join(project, 'Angrid-spatial-ai/reference/lintel-house-preview/public');
const three = path.join(project, 'Angrid-spatial-ai/reference/openPlan3D/node_modules/three');
const port = Number(process.argv[2] || 8897);
const mime = { '.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8',
  '.mjs':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8',
  '.json':'application/json','.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg',
  '.webp':'image/webp','.svg':'image/svg+xml','.glb':'model/gltf-binary',
  '.bin':'application/octet-stream','.mp4':'video/mp4','.ogg':'audio/ogg',
  '.woff':'font/woff','.woff2':'font/woff2','.hdr':'image/vnd.radiance' };
const inside = (file, root) => file === root || file.startsWith(root + path.sep);

function resolveFile(urlPath) {
  if (urlPath === '/我的世界_剪去片头.mp4') return path.join(here, '..', '我的世界_剪去片头.mp4');
  if (urlPath === '/') return path.join(here, 'index.html');
  if (urlPath === '/lintel-3d.html') return path.join(lintel, 'lintel-3d.html');
  if (urlPath.startsWith('/assets/')) return path.resolve(lintel, '.' + urlPath);
  if (urlPath.startsWith('/@three/')) return path.resolve(three, urlPath.slice('/@three/'.length));
  if (['/reference/', '/Angrid-spatial-ai/', '/ppt/'].some(prefix => urlPath.startsWith(prefix)))
    return path.resolve(project, '.' + urlPath);
  return path.resolve(here, '.' + urlPath);
}

const server = createServer(async (req, res) => {
  try {
    const urlPath = decodeURIComponent(new URL(req.url || '/', 'http://127.0.0.1').pathname);
    if (urlPath === '/house-source.json') {
      const src = '/reference/开场设计/样片试制/matchbox_to_mesh/index.html';
      res.writeHead(200, { 'Content-Type':'application/json; charset=utf-8' });
      res.end(JSON.stringify({src: existsSync(resolveFile(src)) ? src : null}));
      return;
    }
    const file = resolveFile(urlPath);
    if (![here, project, lintel, three].some(root => inside(file, root))) throw new Error('Invalid path');
    const info = await stat(file);
    if (!info.isFile()) throw new Error('Not a file');
    const headers = { 'Content-Type': mime[path.extname(file).toLowerCase()] || 'application/octet-stream',
      'Accept-Ranges':'bytes', 'Cache-Control':'no-store' };
    const range = req.headers.range || '';
    const match = range.startsWith('bytes=') ? range.slice(6).split('-') : null;
    if (match) {
      const start = match[0] ? Number(match[0]) : 0;
      const end = match[1] ? Math.min(Number(match[1]), info.size - 1) : info.size - 1;
      if (start > end || end >= info.size) { res.writeHead(416); res.end(); return; }
      res.writeHead(206, { ...headers, 'Content-Range': 'bytes ' + start + '-' + end + '/' + info.size,
        'Content-Length': end - start + 1 });
      createReadStream(file, { start, end }).pipe(res);
    } else {
      res.writeHead(200, { ...headers, 'Content-Length': info.size });
      createReadStream(file).pipe(res);
    }
  } catch (error) {
    res.writeHead(404, { 'Content-Type':'text/plain; charset=utf-8' });
    res.end(String(error));
  }
});

server.listen(port, '127.0.0.1', () => {
  console.log('第一部分网页： http://127.0.0.1:' + port + '/');
});
