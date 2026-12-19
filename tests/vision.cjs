// Real offline integration. See docs/照片分析模型.md for fixtures and setup.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const {randomUUID}=require('node:crypto');
const engine=process.env.ENGINE||'chromium';
const launcher=require(process.env.CLOUD_DRIVE_PLAYWRIGHT||'playwright')[engine];
const repo=path.resolve(__dirname,'..'), work=path.join(repo,'.work');
const samples=process.argv.slice(2).map(f=>fs.readFileSync(f));
assert.equal(samples.length,2,'请依次提供 astronaut.png 和 chelsea.png 的本地路径');
const scratch=path.join(work,'vision');
fs.mkdirSync(scratch,{recursive:true});
const root=fs.mkdtempSync(path.join(scratch,'check-'));
const program=process.platform==='win32'?'cloud-drive.exe':'cloud-drive';
let browser,server,page;
const errors=[];
(async()=>{
  const exe=path.join(root,program);
  fs.copyFileSync(path.join(work,'target',process.env.PROFILE||'debug',program),exe);
  const dir=path.join(root,'models');
  fs.mkdirSync(dir);
  for (const item of require('../tools/models.json'))
    fs.copyFileSync(path.join(process.env.CLOUD_DRIVE_TEST_ASSETS||repo,'models',item.name),path.join(dir,item.name));
  server=spawn(exe,['--port','0'],{cwd:root,stdio:['ignore','pipe','inherit']});
  const [line]=await once(server.stdout,'data');
  const url=line.toString().match(/http:\/\/127\.0\.0\.1:\d+/)[0];
  browser=await launcher.launch({headless:true,downloadsPath:root});
  page=await browser.newPage({viewport:{width:1280,height:780}});
  page.setDefaultTimeout(12000);
  page.on('pageerror',e=>{errors.push(e.message);console.error(e.message)});
  page.on('request',r=>{if (/^https?:/.test(r.url()) && new URL(r.url()).origin!==url) errors.push(r.url())});
  const btn=(name,scope=page)=>scope.getByRole('button',{name,exact:true});
  const model=()=>page.request.get(url+'/api/models');
  const state=async()=>await (await page.request.get(url+'/api/state')).json();
  const headers={'X-Drive':'1'};
  const action=async(action,data={})=>{
    const res=await page.request.post(url+'/api/action',{headers,data:{key:randomUUID(),action,...data}});
    const result=await res.json();
    assert.ok(res.ok(),JSON.stringify(result));
    return result;
  };
  assert.equal((await model()).status(),401);
  assert.equal((await page.request.get(url+'/models/vocab.txt')).status(),404);
  await action('setup',{name:'owner',password:randomUUID()});
  const {admin}=await state();
  await action('adminSettings',{...admin.settings,settingsRev:admin.settingsRev,ocr:false});
  const assets=await (await model()).json();
  assert.equal(assets.faces && assets.clip,true);
  assert.equal((await page.request.get(url+'/models/unknown.js')).status(),404);
  const script=path.join(dir,'face-api.min.js');
  const original=fs.readFileSync(script);
  const damaged=Buffer.from(original);
  damaged[0]^=1;
  fs.writeFileSync(script,damaged);
  assert.equal((await page.request.get(url+'/models/face-api.min.js')).status(),404);
  assert.equal((await (await model()).json()).faces,false);
  fs.writeFileSync(script,original);
  await page.goto(url+'/#admin/0');
  await btn('媒体索引').click();
  for (const pack of ['人脸模型','中文图文模型']) {
    await btn('校验'+pack).click();
    await page.getByText(pack+'校验通过',{exact:true}).waitFor();
  }
  for (const name of ['人脸','场景与物体','语义搜索']) {
    await btn('开启'+name).click();
    await btn('关闭'+name).waitFor();
  }
  assert.ok(await btn('移除人脸模型').isDisabled());
  assert.equal((await page.request.post(url+'/api/models',{
    headers,data:{pack:'faces',action:'remove',confirm:true}
  })).status(),409);
  await page.goto('about:blank');
  for (const [name,sample] of [['astronaut.png',samples[0]],['chelsea.png',samples[1]],['again.png',samples[0]]]) {
    const n=await action('createUpload',{parent:-1,name,size:sample.length});
    const part=await page.request.post(url+'/api/part?id='+n.id+'&offset=0',{headers,data:sample});
    assert.ok(part.ok());
    const saved=await action('finishUpload',{id:n.id});
    await action('saveUpload',{id:n.id,rev:saved.rev});
  }
  // The browser never dispatches work or fetches the model. Wait for all
  // results while the application isn't loaded in any tab.
  const end=Date.now()+90000;
  for(;;){
    const all=(await state()).nodes;
    const status=all.flatMap(n=>Object.entries(n.photo.index).filter(([k])=>k!=='speech').map(([,s])=>s));
    assert(!status.includes('error'),JSON.stringify(all.map(n=>n.photo.errors)));
    if(status.every(s=>s==='ready'))break;
    assert(Date.now()<end,JSON.stringify(status));
    await page.waitForTimeout(300)
  }
  await page.goto(url+'/#tasks/index');
  await page.waitForFunction(()=>document.querySelector('.photo-ops')?.textContent.includes('待处理 0 · 失败 0'),
    null,{timeout:90000});
  const nodes=(await state()).nodes;
  const a=nodes.find(n=>n.name==='astronaut.png').photo, c=nodes.find(n=>n.name==='chelsea.png').photo;
  assert.equal(a.faces.length,1);
  assert.ok(a.faces[0].box.every(x=>x>=0 && x<=1));
  assert.ok(a.people.length===1);
  assert.deepEqual(a.people,nodes.find(n=>n.name==='again.png').photo.people);
  assert.equal(c.faces.length,0);
  assert.ok(a.scenes.includes('太空') && c.scenes.includes('宠物猫'));
  assert.equal(a.semantic,undefined);
  const scores=await page.evaluate(async sources=>{
    const result=await DriveVision.semantic('一只猫',false);
    return sources.map(id=>result[id].score);
  },[a.source,c.source]);
  assert.ok(scores[0]<.34 && scores[1]>.34,JSON.stringify(scores));
  await btn('高级搜索').click();
  const filters=page.locator('dialog.search-editor');
  await filters.getByLabel('筛选字段').selectOption('semantic');
  await filters.getByLabel('关键词').fill('一只猫');
  await btn('应用筛选',filters).click();
  const matches=page.locator('.results tbody tr');
  await matches.filter({hasText:'chelsea.png'}).getByText(/相似度/).waitFor();
  assert.equal(await matches.count(),1);
  await page.locator('.sidebar .nav-item').filter({hasText:'任务与记录'}).click();
  await btn('后台索引').click();
  await btn('媒体索引').click();
  await btn('关闭人脸').click();
  await btn('开启人脸').waitFor();
  const off=await state();
  assert.equal(off.photoStats.faces.count,2);
  await page.setViewportSize({width:320,height:220});
  const dialog=page.locator('.photo-ops dialog[open]');
  await btn('清除人脸索引').click();
  await dialog.waitFor();
  assert.ok(await dialog.evaluate(d=>d.scrollHeight>d.clientHeight && d.scrollWidth<=d.clientWidth+1));
  await btn('取消',dialog).click();
  await btn('移除人脸模型').click();
  await btn('移除人脸模型',dialog).click();
  await page.getByText('人脸模型已移除',{exact:true}).waitFor();
  assert.equal((await (await model()).json()).faces,false);
  assert.equal((await state()).photoStats.faces.count,2);
  await btn('清除人脸索引').click();
  await btn('清除人脸索引',dialog).click();
  await page.getByText('清除人脸索引已提交').waitFor();
  assert.equal((await state()).photoStats.faces.count,0);
  assert.ok(fs.existsSync(path.join(dir,'clip.onnx')));
  assert.deepEqual(errors,[]);
  console.log(engine,'媒体分析通过',a.scenes,c.scenes,scores);
})().catch(async e=>{
  console.error(e);
  if (page) console.error((await page.locator('body').innerText()).slice(-2200));
  process.exitCode=1;
}).finally(async()=>{
  if(browser) await browser.close();
  if(server && server.exitCode===null && server.signalCode===null){
    const exited=once(server,'exit');
    server.kill();
    await exited;
  }
  fs.rmSync(root,{force:true,recursive:true,maxRetries:5});
});
