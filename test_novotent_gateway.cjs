const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('fs');const os=require('os');const path=require('path');const http=require('http');
const {createGateway}=require('./novotent_gateway.cjs');
test('served commit, lazy chunks, authentication forwarding and atomic switch',async()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'novotent-gateway-'));
  const servers=[];
  async function listen(server){servers.push(server);await new Promise(r=>server.listen(0,'127.0.0.1',r));return server.address().port;}
  try {
    const api=http.createServer((req,res)=>{let body='';req.on('data',b=>body+=b);req.on('end',()=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify({path:req.url,auth:req.headers.authorization,body}));});});
    const backendPort=await listen(api);
    for(const [name,commit] of [['old','a'.repeat(40)],['new','b'.repeat(40)]]) {
      const build=path.join(root,name);fs.mkdirSync(path.join(build,'static/js'),{recursive:true});
      fs.writeFileSync(path.join(build,'release.json'),JSON.stringify({commit}));
      fs.writeFileSync(path.join(build,'index.html'),`<script src="/static/js/${name}.js"></script>`);
      fs.writeFileSync(path.join(build,`static/js/${name}.js`),'onApprovePoisk');
    }
    const pointer=path.join(root,'current.json');
    const activate=(name,paused=false)=>{const next=pointer+'.tmp';fs.writeFileSync(next,JSON.stringify({commit:(name==='old'?'a':'b').repeat(40),build:path.join(root,name),backendPort,paused,previousBuilds:name==='new'?[path.join(root,'old')]:[]}));fs.renameSync(next,pointer);};
    activate('old');const port=await listen(createGateway(pointer));const base=`http://127.0.0.1:${port}`;
    assert.equal((await (await fetch(base+'/__release')).json()).commit,'a'.repeat(40));
    let html=await fetch(base+'/sales');assert.match(await html.text(),/old.js/);assert.equal(html.headers.get('Cache-Control'),'no-store');
    assert.equal(await (await fetch(base+'/static/js/old.js')).text(),'onApprovePoisk');
    const posted=await (await fetch(base+'/__backend/api/sales-save',{method:'POST',headers:{Authorization:'Bearer synthetic-test'},body:'draft'})).json();
    assert.deepEqual(posted,{path:'/api/sales-save',auth:'Bearer synthetic-test',body:'draft'});
    activate('new');assert.equal((await (await fetch(base+'/__release')).json()).commit,'b'.repeat(40));
    assert.match(await (await fetch(base+'/')).text(),/new.js/);
    assert.equal(await (await fetch(base+'/static/js/old.js')).text(),'onApprovePoisk','Old tabs retain their lazy chunks');
    activate('new',true);
    assert.equal((await fetch(base+'/__backend/api/sales-save',{method:'POST',body:'must not reach API'})).status,503);
    assert.equal((await fetch(base+'/static/js/missing.js')).status,404);
    activate('old');assert.equal((await (await fetch(base+'/__release')).json()).commit,'a'.repeat(40));
    fs.writeFileSync(pointer,'invalid');assert.equal((await fetch(base+'/')).status,503);
  } finally {
    await Promise.all(servers.map(server=>new Promise(r=>{server.closeAllConnections();server.close(r);} )));
    fs.rmSync(root,{recursive:true,force:true});
  }
});
