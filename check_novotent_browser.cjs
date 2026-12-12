// Real compiled UI, synthetic API only. No database or VM is contacted.
const {createGateway}=require('./novotent_gateway.cjs');
const fs=require('fs'),path=require('path'),os=require('os'),assert=require('assert/strict');
async function main(){
  const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
  const build=path.resolve(process.argv[2]);
  const commit=JSON.parse(fs.readFileSync(path.join(build,'release.json'))).commit;
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'novotent-browser-'));
  const pointer=path.join(root,'current.json');
  fs.writeFileSync(pointer,JSON.stringify({commit,build,backendPort:1}));
  const server=createGateway(pointer);await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const base=`http://127.0.0.1:${server.address().port}`;
  let browser;
  try{
    browser=await chromium.launch({headless:true,...(process.env.BROWSER_CHANNEL?{channel:process.env.BROWSER_CHANNEL}:{})});
    for(const role of ['admin','sales','tester']){
      const context=await browser.newContext();
      await context.addCookies([{name:'userAuth',value:encodeURIComponent(JSON.stringify({isAuthenticated:true,username:'synthetic',roleName:role,displayName:'Synthetic',expiresAt:'2099-01-01T00:00:00Z',sessionToken:'synthetic'})),url:base}]);
      const page=await context.newPage();
      page.on('pageerror',error=>console.error('BROWSER_ERROR',error.message));
      await page.route('**/*',async route=>{
        const url=new URL(route.request().url());
        if(url.origin!==base){await route.abort();return;}
        if(url.pathname.startsWith('/__backend/')){
          await route.fulfill({json:{success:true,data:[],exists:false,notifications:[],chats:[],rooms:[],departments:{},messages:[]}});return;
        }
        await route.continue();
      });
      await page.goto(base+'/sales');
      try {await page.getByRole('button',{name:/Добавить новые данные/i}).click();}
      catch(error){console.error('PAGE_TEXT',(await page.locator('body').innerText()).slice(0,3500));throw error;}
      const poisk=page.getByRole('button',{name:'Утвердить ПОиСК',exact:true});
      await poisk.first().waitFor({state:'visible',timeout:30000});
      assert.equal(await poisk.count(),2,'Expected POiSK in header and footer');
      console.log(JSON.stringify({role,commit,poiskButtons:await poisk.count(),result:'visible'}));
      await context.close();
    }
  } finally{
    if(browser)await browser.close();
    await new Promise(r=>{server.closeAllConnections();server.close(r);});
    fs.rmSync(root,{recursive:true,force:true});
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
