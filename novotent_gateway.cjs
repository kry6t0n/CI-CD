// Stable entry point: immutable production assets and same-origin API proxy.
// No npm dependencies, no application secrets, no development-server cache.
const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

function createGateway(pointer) {
  return http.createServer((req, res) => {
    let active;
    try {
      active = JSON.parse(fs.readFileSync(pointer, 'utf8'));
      if (!/^[a-f0-9]{40}$/.test(active.commit) || !Number.isInteger(active.backendPort) || active.backendPort < 1 || active.backendPort > 65535) throw Error();
      const release = JSON.parse(fs.readFileSync(path.join(active.build, 'release.json'), 'utf8'));
      if (release.commit !== active.commit) throw Error();
    } catch { res.writeHead(503); res.end('Release unavailable'); return; }
    res.setHeader('X-Release-Commit', active.commit);
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname === '/__release') {
      res.setHeader('Cache-Control', 'no-store');
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify({commit: active.commit})); return;
    }
    if (url.pathname.startsWith('/__backend/')) {
      if (active.paused && !['GET','HEAD','OPTIONS'].includes(req.method) && url.pathname !== '/__backend/auth/login') {
        res.writeHead(503,{'Retry-After':'10'});res.end('Deployment in progress');return;
      }
      const upstream = http.request({host:'127.0.0.1', port:active.backendPort,
        path:req.url.slice('/__backend'.length),method:req.method,
        headers:{...req.headers,host:`127.0.0.1:${active.backendPort}`}}, remote => {
        res.writeHead(remote.statusCode, {...remote.headers,'X-Release-Commit':active.commit}); remote.pipe(res);
      });
      upstream.setTimeout(300000,()=>upstream.destroy());
      upstream.on('error',()=>{ if (!res.headersSent) res.writeHead(502); res.end(); });
      req.on('aborted',()=>upstream.destroy()); req.pipe(upstream); return;
    }
    if (!['GET','HEAD'].includes(req.method)) {res.writeHead(405);res.end();return;}
    let filename;
    try {
      const decoded = decodeURIComponent(url.pathname);
      const root=path.resolve(active.build);
      filename=path.resolve(root,'.'+decoded);
      if (!filename.startsWith(root+path.sep) && filename!==root) throw Error();
      if (!fs.existsSync(filename) || fs.statSync(filename).isDirectory()) {
        // Tabs opened before a switch can still request a previous hashed chunk.
        if (decoded.startsWith('/static/') && Array.isArray(active.previousBuilds)) {
          for (const previous of active.previousBuilds.slice(0,2)) {
            const oldRoot=fs.realpathSync(previous);
            const oldFile=path.resolve(oldRoot,'.'+decoded);
            if (oldFile.startsWith(oldRoot+path.sep) && fs.existsSync(oldFile) && fs.realpathSync(oldFile).startsWith(oldRoot+path.sep)) {
              filename=oldFile; break;
            }
          }
        }
      }
      if (!fs.existsSync(filename) || fs.statSync(filename).isDirectory()) {
        if (path.extname(decoded)) {res.writeHead(404);res.end();return;}
        filename=path.join(root,'index.html');
      }
      const real=fs.realpathSync(filename);
      const allowed=[root,...(active.previousBuilds||[]).slice(0,2)];
      if (!allowed.some(folder=>real.startsWith(fs.realpathSync(folder)+path.sep))) throw Error();
      const body=fs.readFileSync(filename);
      const types={'.html':'text/html; charset=utf-8','.js':'application/javascript; charset=utf-8','.css':'text/css; charset=utf-8','.json':'application/json','.svg':'image/svg+xml','.png':'image/png','.ico':'image/x-icon','.woff2':'font/woff2'};
      res.setHeader('Content-Type',types[path.extname(filename)]||'application/octet-stream');
      // Never allow a cached HTML document to mix chunks from different releases.
      res.setHeader('Cache-Control','no-store');
      res.setHeader('X-Content-Type-Options','nosniff');
      res.setHeader('ETag','"'+crypto.createHash('sha256').update(body).digest('hex')+'"');
      res.end(req.method==='HEAD'?undefined:body);
    } catch {res.writeHead(400);res.end('Invalid asset');}
  });
}
module.exports={createGateway};
if (require.main===module) {
  const [pointer,port,host='127.0.0.1']=process.argv.slice(2);
  if (!pointer || !/^\d+$/.test(port||'')) throw Error('Usage: node novotent_gateway.cjs pointer.json port [bind-host]');
  createGateway(path.resolve(pointer)).listen(Number(port),host);
}
