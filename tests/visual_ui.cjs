// No optional models. Real image search with two spaces and a local clipboard.
const assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
const {spawn,execFileSync}=require('node:child_process');
const {once}=require('node:events');
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.CLOUD_DRIVE_PLAYWRIGHT||'playwright');
const work=path.resolve(__dirname,'../.work');
const root=fs.mkdtempSync(path.join(work,'visual-ui-'));
const program=process.platform==='win32'?'cloud-drive.exe':'cloud-drive';
let server,browser,page;

(async()=>{
  const exe=path.join(root,program);
  fs.copyFileSync(path.join(work,'target',process.env.PROFILE||'debug',program),exe);
  server=spawn(exe,['--port','0'],{cwd:root,stdio:['ignore','pipe','inherit']});
  const [line]=await once(server.stdout,'data');
  const url=line.toString().match(/http:\/\/127\.0\.0\.1:\d+/)[0];
  browser=await chromium.launch({headless:true,downloadsPath:root});
  const wide={width:1440,height:900},narrow={width:320,height:240};
  page=await browser.newPage({viewport:wide});
  page.setDefaultTimeout(6000);
  const errors=[];
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',msg=>{if(msg.type()==='error'&&msg.text().includes('Error:'))errors.push(msg.text())});
  const state=async()=>(await page.request.get(url+'/api/state')).json();
  const btn=(name,scope=page)=>scope.getByRole('button',{name,exact:true});
  const setup=await page.request.post(url+'/api/action',{headers:{'X-Drive':'1'},
    data:{action:'setup',name:'visual-owner',password:randomUUID(),key:randomUUID()}});
  assert.ok(setup.ok(),await setup.text());
  await page.goto(url);
  const headers={'X-Drive':'1'};
  async function action(action,data){
    const response=await page.request.post(url+'/api/action',{headers,data:{action,key:randomUUID(),...data}});
    assert.ok(response.ok(),await response.text());
    return response.json()
  }
  async function upload(name,parent,data){
    const {id}=await action('createUpload',{name,parent,size:data.length});
    const part=await page.request.post(url+'/api/part?id='+id+'&offset=0',{headers,data});
    assert.ok(part.ok());
    const {rev}=await action('finishUpload',{id});
    return (await action('saveUpload',{id,rev})).node
  }
  async function reachable(target){
    await target.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    assert(await target.evaluate(el=>{
      const box=el.getBoundingClientRect();
      const at=document.elementFromPoint(box.x+box.width/2,box.y+box.height/2);
      const panel=el.closest('dialog,.main,.topbar');
      return el.contains(at)&&panel.scrollWidth<=panel.clientWidth+1&&document.documentElement.scrollWidth===innerWidth
    }),'窄窗口需可滚动操作 '+await target.innerText())
  }
  const sample=await page.evaluate(async()=>{
    const canvas=document.createElement('canvas');
    canvas.width=320;canvas.height=192;
    const ctx=canvas.getContext('2d');
    ctx.fillStyle='#084d62';ctx.fillRect(0,0,320,192);
    ctx.fillStyle='#ded981';ctx.fillRect(48,40,160,140);
    ctx.fillStyle='#d67c59';ctx.fillRect(190,84,126,36);
    const image=canvas.toDataURL().split(',')[1];
    const stream=canvas.captureStream(10);
    const recorder=new MediaRecorder(stream,{mimeType:'video/webm'});
    const done=new Promise(resolve=>recorder.ondataavailable=e=>resolve(e.data.arrayBuffer()));
    recorder.start();
    for(let i=0;i<6;i++){
      ctx.fillStyle='white';ctx.fillRect(i*32,0,32,12);
      await new Promise(resolve=>setTimeout(resolve,110))
    }
    recorder.stop();
    const video=Array.from(new Uint8Array(await done));
    stream.getTracks().forEach(track=>track.stop());
    return {image,video}
  });
  const data=Buffer.from(sample.image,'base64');
  const file=await upload('画面.png',0,data),copy=await upload('备份.png',-1,data);
  const clip=await upload('短片.webm',0,Buffer.from(sample.video));
  let before;
  const deadline=Date.now()+25000;
  for(;;){
    before=await state();
    if(before.nodes.find(n=>n.id===file).media.index.visual==='ready'&&
        before.nodes.find(n=>n.id===clip).media.index.visual==='error')break;
    assert(Date.now()<deadline,JSON.stringify(before.background));
    await page.waitForTimeout(120)
  }
  assert.equal(before.photoStats.visual.count,1);
  const video=before.nodes.find(n=>n.id===clip);
  await page.reload();
  const top=page.locator('.topbar'),box=page.locator('dialog.visual-picker[open]');
  const picker=()=>btn('以图搜图',top).click();
  const find=()=>btn('开始搜索',box).click();
  const results=page.locator('.results tr[data-node]');
  const row=id=>page.locator('.results tr[data-node="'+id+'"]');
  const photo=box.locator('canvas');
  const player=page.locator('dialog.portable[open]');
  const submitPicture=async(mode='auto')=>{
    await box.getByLabel('匹配方式').selectOption(mode);
    await find()
  };
  let searches=0;
  page.on('request',req=>{if(req.url().startsWith(url+'/api/visual?'))searches++});

  await picker();
  await box.locator('input[type=file]').setInputFiles({name:'broken.png',mimeType:'image/png',buffer:Buffer.from('broken')});
  await box.getByRole('alert').waitFor();
  await box.locator('input[type=file]').setInputFiles({name:'example.png',mimeType:'image/png',buffer:data});
  await photo.waitFor();
  assert(await box.locator('option[value=content]').evaluate(item=>item.disabled));
  const area=await photo.boundingBox();
  await page.mouse.move(area.x+4,area.y+4);
  await page.mouse.down();
  await page.mouse.move(area.x+area.width/2,area.y+area.height/2,{steps:3});
  await page.mouse.up();
  await box.locator('.visual-region').waitFor();
  await btn('使用整张图',box).click();
  await box.locator('summary').click();
  await box.getByLabel('左边界').fill('5');
  await box.getByLabel('右边界').fill('95');
  if(process.env.UI_SCREENSHOTS==='1'){
    fs.mkdirSync(path.join(work,'screenshots'),{recursive:true});
    await page.screenshot({path:path.join(work,'screenshots','visual.png'),animations:'disabled'})
  }
  const canceled=page.waitForRequest(req=>req.url().includes('/api/visual?'));
  let release;
  const gate=new Promise(resolve=>{release=resolve});
  await page.route('**/api/visual?*',async route=>{
    await gate;
    await route.fulfill({json:{matches:{},indexed:0,total:0}})
  },{times:1});
  await find();
  const request=await canceled;
  assert.equal(request.headers()['x-drive-user'],String(before.user.id));
  const width=await page.evaluate(async bytes=>{
    const image=await createImageBitmap(await (await fetch('data:image/jpeg;base64,'+bytes)).blob());
    return image.width
  },request.postDataBuffer().toString('base64'));
  assert.equal(width,288,'只向服务器发送已框选的部分');
  await btn('移除搜索图片').click();
  release();
  await btn('上传').waitFor();

  // Dropping into search must never hit the normal upload handler.
  const sendImage=(target,kind)=>target.evaluate((el,{image,kind})=>{
    const dt=new DataTransfer();
    dt.items.add(new File([Uint8Array.from(atob(image),ch=>ch.charCodeAt(0))],'example.png',{type:'image/png'}));
    const ev=kind==='paste'?new ClipboardEvent('paste',{clipboardData:dt,bubbles:true})
      :new DragEvent('drop',{dataTransfer:dt,bubbles:true});
    el.dispatchEvent(ev)
  },{image:sample.image,kind});
  await sendImage(top.locator('input'),'drop');
  await photo.waitFor();
  await page.route('**/api/visual?*',r=>r.fulfill({status:409,json:{error:'测试请求中断'}}),{times:1});
  await submitPicture('same');
  await page.getByText('测试请求中断').waitFor();
  await btn('重试').click();
  await row(file).waitFor();await row(copy).waitFor();
  assert.equal(await results.count(),2);
  assert.equal(await btn('保存视图').count(),0);
  assert.equal(await page.getByLabel('排序方式').inputValue(),'relevance');
  await page.getByLabel('全选',{exact:true}).check();
  await page.getByText('已选 2 项',{exact:true}).first().waitFor();
  await btn('取消选择',page.locator('.toolbar')).click();

  const scope=page.getByLabel('所属空间'),prior=searches;
  await scope.selectOption('files');
  await row(copy).waitFor({state:'hidden'});await row(file).waitFor();
  await scope.selectOption('photos');
  await row(file).waitFor({state:'hidden'});await row(copy).waitFor();
  await scope.selectOption('all');
  await row(file).waitFor();
  await btn('高级搜索').click();
  const editor=page.locator('dialog.search-editor');
  await editor.getByLabel('筛选字段').first().selectOption('name');
  await editor.getByLabel('关键词').first().fill('备份');
  await btn('应用筛选',editor).click();
  await row(file).waitFor({state:'hidden'});await row(copy).waitFor();
  assert.equal(searches,prior,'更改范围或输入条件无需重新上传查询图');
  const after=await state();
  assert.equal(after.user.used,before.user.used);
  assert.equal(after.uploads.length,before.uploads.length);
  assert.equal(after.records.length,before.records.length);
  await btn('退出搜索').click();

  const large=await page.addStyleTag({content:':root{font-size:24px!important}'});
  await page.setViewportSize(narrow);
  await reachable(btn('以图搜图',top));
  await sendImage(top.locator('input'),'paste');
  await photo.waitFor();
  await reachable(btn('选择图片',box).or(btn('更换图片',box)));
  await reachable(box.getByLabel('匹配方式'));
  await reachable(btn('开始搜索',box));
  await submitPicture('similar');
  await row(copy).waitFor();
  await reachable(btn('调整以图搜图'));
  await reachable(row(copy).getByRole('button',{name:'打开所在位置 备份.png'}));
  await reachable(btn('退出搜索'));
  await btn('退出搜索').click();
  await large.evaluate(el=>el.remove());
  await page.setViewportSize(wide);
  await picker();
  await btn('网盘图片',box).click();
  await box.getByRole('button',{name:/画面.png/}).click();
  await photo.waitFor();
  await find();
  await row(copy).waitFor();
  await btn('打开所在位置 备份.png').click();
  await page.locator('[data-node="'+copy+'"]:focus').waitFor();
  assert(!await page.evaluate(()=>!!history.state?.driveSearch));
  await btn('查看照片 备份.png').click();
  await btn('用此图搜索').click();
  await photo.waitFor();
  await btn('取消',box).click();
  await btn('关闭媒体面板').click();

  // The isolated executable has no video decoder. Inject only the ranking
  // and times. The WebM, current-frame capture and playback are real.
  await btn('我的文件',page.locator('.sidebar')).click();
  await btn('画面.png 更多').click();
  await btn('用此图搜索').click();
  await photo.waitFor();
  await btn('取消',box).click();
  await page.keyboard.press('Escape');
  await page.locator('[data-node="'+clip+'"]').press('Enter');
  await page.waitForFunction(()=>document.querySelector('.portable video')?.readyState>=2);
  await btn('用当前画面搜索',player).click();
  await photo.waitFor();
  assert.equal(await photo.evaluate(c=>c.width),320);
  const source=before.nodes.find(n=>n.id===file).media.source;
  await page.route('**/api/visual?*',r=>r.fulfill({json:{semantic:false,total:2,indexed:2,note:'',
    matches:{[video.media.source]:{score:.98,kind:'same',times:[.3,.1]},[source]:{score:.99,kind:'content',times:[]}}}}),{times:1});
  await find();
  await row(clip).waitFor();
  assert.equal(await results.first().getAttribute('data-node'),String(clip));
  await row(clip).getByText(/相同画面 · 匹配度 0.980/).waitFor();
  await row(clip).press('Enter');
  const seek=t=>page.waitForFunction(t=>{
    const el=document.querySelector('.portable video');
    return el&&!el.seeking&&Math.abs(el.currentTime-t)<.01
  },t);
  await seek(.3);
  await btn('下一处',player).click();await seek(.1);
  await btn('关闭',player).click();
  await btn('退出搜索').click();
  assert.equal(await page.getByLabel('排序方式').inputValue(),'modified');

  await btn('管理员',page.locator('.sidebar')).click();
  await btn('媒体索引').click();
  await page.setViewportSize(narrow);
  const step=page.getByRole('combobox',{name:'视频采样间隔'});
  await reachable(step);
  for(const value of [2,5,1]){
    await step.selectOption(String(value));
    await page.getByText('视频采样间隔已设为 '+value+' 秒',{exact:false}).first().waitFor();
    assert.equal((await state()).photoSettings.visualStep,value)
  }
  await reachable(btn('重建以图搜图索引'));
  await reachable(btn('关闭以图搜图'));
  await btn('关闭以图搜图').click();
  await btn('清除以图搜图索引').click();
  const confirm=page.locator('.photo-ops dialog[open]');
  await reachable(btn('取消',confirm));
  await btn('取消',confirm).click();
  assert.equal((await state()).photoStats.visual.count,before.photoStats.visual.count);
  await picker();
  await box.getByText(/以图搜图已关闭/).waitFor();
  assert.equal(await btn('开始搜索',box).count(),0);
  await btn('取消',box).click();
  await reachable(btn('开启以图搜图'));
  await btn('开启以图搜图').click();
  await btn('关闭以图搜图').waitFor();

  if(process.argv.includes('--real')){
    // Only second six contains the query picture. The exact same browser
    // interaction now exercises the real search service, demuxer and player.
    const helpers=path.join(root,'helpers'),suffix=process.platform==='win32'?'.exe':'';
    fs.mkdirSync(helpers);
    const assets=process.env.CLOUD_DRIVE_TEST_ASSETS||path.join(work,'media');
    for(const tool of ['ffmpeg','ffprobe']){
      fs.copyFileSync(path.join(assets,'helpers',tool+suffix),path.join(helpers,tool+suffix));
    }
    const output=path.join(root,'six.webm');
    execFileSync(path.join(helpers,'ffmpeg'+suffix),['-v','error','-f','image2pipe','-framerate','1',
      '-i','pipe:0','-vf',"drawbox=color=black:t=fill:enable='not(eq(t,6))'",
      '-pix_fmt','yuv420p','-c:v','libvpx','-b:v','1M',output],
      {input:Buffer.concat(Array(20).fill(data)),cwd:root});
    const six=await upload('第六秒.webm',0,fs.readFileSync(output));
    const end=Date.now()+30000;
    for(;;){
      const item=(await state()).nodes.find(n=>n.id===six).media;
      if(item.index.visual==='ready')break;
      assert(item.index.visual==='pending'&&Date.now()<end,JSON.stringify(item.errors));
      await page.waitForTimeout(150)
    }
    await page.setViewportSize(wide);
    await page.goto('about:blank');
    await page.goto(url);
    await sendImage(top.locator('input'),'paste');
    await photo.waitFor();
    await submitPicture('same');
    await row(six).getByText('命中时间',{exact:true}).waitFor();
    await row(six).press('Enter');
    await seek(6);
    await page.waitForFunction(()=>{
      const video=document.querySelector('.portable video'),canvas=document.createElement('canvas');
      const ctx=canvas.getContext('2d');
      ctx.drawImage(video,0,0,320,192);
      return ctx.getImageData(100,100,1,1).data[0]>160
    });
    console.log('真实端到端通过，截图定位到 20 秒视频的第 6 秒，播放器显示匹配画面')
  }
  assert.deepEqual(errors,[]);
  console.log('以图搜图界面通过')
})().catch(async error=>{
  console.error(error);process.exitCode=1;
  if(page)console.error((await page.locator('body').innerText()).slice(-1200))
}).finally(async()=>{
  if(browser)await browser.close();
  if(server&&server.exitCode===null&&server.signalCode===null){
    const exited=once(server,'exit');server.kill();await exited
  }
  fs.rmSync(root,{force:true,recursive:true,maxRetries:5})
});
