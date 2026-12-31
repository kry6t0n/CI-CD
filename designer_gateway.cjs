'use strict';
// Stable public port, private control port, and an atomic upstream pointer.
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const crypto = require('node:crypto');

function serve(root) {
  const config = JSON.parse(fs.readFileSync(path.join(root, 'gateway.json'), 'utf8'));
  const journal = path.join(root, 'journal.json');
  let paused = fs.existsSync(journal) &&
    !['success','rolled_back','rejected'].includes(JSON.parse(fs.readFileSync(journal,'utf8')).status);
  let writes = 0;
  let requests = 0;
  const upstreams = {};
  const state = () => JSON.parse(fs.readFileSync(path.join(root, 'active.json'), 'utf8'));
  const json = (res, code, body) => {
    const data = JSON.stringify(body);
    res.writeHead(code, {'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(data), 'Cache-Control': 'no-store'});
    res.end(data);
  };
  const gateway = http.createServer((req, res) => {
    if (req.url === '/__release' && req.method === 'GET') {
      try { return json(res, 200, {project:'designer-web', commit:state().commit}); }
      catch { return json(res, 503, {error:'release_unavailable'}); }
    }
    const mutating = !['GET', 'HEAD', 'OPTIONS'].includes(req.method);
    if (paused && mutating) {
      req.resume();
      res.setHeader('Retry-After', '5');
      return json(res, 503, {error:'update_in_progress', retry:true});
    }
    let active;
    try {
      active = state();
      if (!Number.isInteger(active.port) || active.port < 1024 || active.port > 65535) throw Error('Invalid upstream');
    } catch { req.resume(); return json(res, 503, {error:'upstream_unavailable'}); }
    requests++;
    upstreams[active.port] = (upstreams[active.port] || 0) + 1;
    if (mutating) writes++;
    let finished = false;
    const finish = () => { if (!finished) {finished=true; requests--; upstreams[active.port]--; if(mutating) writes--;} };
    const upstream = http.request({hostname:'127.0.0.1', port:active.port, path:req.url, method:req.method,
      headers:{...req.headers, 'x-forwarded-proto':req.headers['x-forwarded-proto'] || 'http'}}, response => {
      res.writeHead(response.statusCode, {...response.headers, 'x-deployment-release':active.commit});
      response.pipe(res);
      response.on('end', finish);
      response.on('error', () => {finish();res.destroy();});
    });
    upstream.setTimeout(300000, () => upstream.destroy());
    upstream.on('error', () => {finish();if(!res.headersSent) json(res,502,{error:'upstream_unavailable'});else res.destroy();});
    req.on('aborted', () => upstream.destroy());
    res.on('close', () => {upstream.destroy();finish();});
    req.pipe(upstream);
  });
  const control = http.createServer((req, res) => {
    const supplied = Buffer.from(req.headers['x-agent-key'] || '');
    const expected = Buffer.from(config.key);
    if(supplied.length !== expected.length || !crypto.timingSafeEqual(supplied, expected)) return json(res,403,{error:'forbidden'});
    req.resume();
    if(req.method === 'POST' && req.url === '/pause') paused=true;
    else if(req.method === 'POST' && req.url === '/resume') paused=false;
    else if(req.method !== 'GET' || req.url !== '/status') return json(res,404,{error:'not_found'});
    json(res,200,{paused,writes,requests,upstreams});
  });
  control.listen(config.controlPort, '127.0.0.1');
  gateway.listen(config.port, config.host || '127.0.0.1');
  for(const server of [control,gateway]) server.on('error', err => {console.error(err.code);process.exit(1);});
  return {gateway,control};
}
if(require.main === module) serve(process.argv[2]);
module.exports = {serve};
