// A fresh instance with no optional tools or models. Playback and manual
// corrections must still work, even with a video that is only in Files.
const assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.CLOUD_DRIVE_PLAYWRIGHT||'playwright');
const work=path.resolve(__dirname,'../.work');
const root=fs.mkdtempSync(path.join(work,'media-ui-'));
const program=process.platform==='win32'?'cloud-drive.exe':'cloud-drive';
let server,browser,page;

async function sample(){
  const canvas=document.createElement('canvas');
  const ctx=canvas.getContext('2d');
  ctx.fillStyle='#428194';ctx.fillRect(0,0,300,150);
  const image=canvas.toDataURL().split(',')[1];
  const stream=canvas.captureStream(10);
  try{
    const movie=new MediaRecorder(stream,{mimeType:'video/webm'});
    const bytes=new Promise((resolve,reject)=>{
      movie.ondataavailable=event=>resolve(event.data.arrayBuffer());
      movie.onerror=event=>reject(event.error);
    });
    movie.start();
    for(let i=0;i<6;i++){
      ctx.fillStyle='white';ctx.fillRect(i*30,45,30,30);
      await new Promise(resolve=>setTimeout(resolve,110))
    }
    movie.stop();
    return {image,video:Array.from(new Uint8Array(await bytes))}
  }finally{for(const track of stream.getTracks())track.stop()}
}

async function reachable(target){
  await target.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
  assert(await target.evaluate(el=>{
    const box=el.getBoundingClientRect(),at=document.elementFromPoint(box.x+box.width/2,box.y+box.height/2);
    const panel=el.closest('dialog,.photo-page,.main');
    return el.contains(at)&&panel.scrollWidth<=panel.clientWidth+1&&document.documentElement.scrollWidth===innerWidth
  }),'窄屏滚动后应能操作 '+await target.innerText())
}

(async()=>{
  const exe=path.join(root,program);
  fs.copyFileSync(path.join(work,'target',process.env.PROFILE||'debug',program),exe);
  server=spawn(exe,['--port','0'],{cwd:root,stdio:['ignore','pipe','inherit']});
  const [line]=await once(server.stdout,'data');
  const url=line.toString().match(/http:\/\/127\.0\.0\.1:\d+/)[0];
  browser=await chromium.launch({headless:true,downloadsPath:root});
  const wide={width:1440,height:900},narrow={width:320,height:240};
  page=await browser.newPage({viewport:wide});
  page.setDefaultTimeout(8000);
  const errors=[];
  page.on('pageerror',error=>{errors.push(error.message);console.error(error)});
  page.on('console',line=>{if(line.type()==='error'&&line.text().includes('Error:'))errors.push(line.text().slice(0,300))});
  const state=async()=>(await page.request.get(url+'/api/state')).json();
  const btn=(name,scope=page)=>scope.getByRole('button',{name,exact:true});
  const nav=name=>btn(name,page.locator('.sidebar nav')).click();
  const dialog=page.locator('dialog.ph-dialog[open]'),player=page.locator('dialog.portable[open]');
  const wall=page.locator('.photo-page');
  const upload=async(label,files)=>{
    const chooser=page.waitForEvent('filechooser');
    await btn(label).click();
    const picker=await chooser;
    if(label==='上传照片和视频')assert.match(await picker.element().getAttribute('accept'),/\.webm/);
    await picker.setFiles(files)
  };
  const setup=await page.request.post(url+'/api/action',{headers:{'X-Drive':'1'},
    data:{action:'setup',name:'media-owner',password:randomUUID(),key:randomUUID()}});
  assert.ok(setup.ok(),await setup.text());
  await page.goto(url);
  const data=await page.evaluate(sample);
  const movie={name:'文件夹里的片段.webm',mimeType:'video/webm',buffer:Buffer.from(data.video)};
  const image={name:'照片.png',mimeType:'image/png',buffer:Buffer.from(data.image,'base64')};
  await upload('上传',movie);
  await btn(movie.name+' 更多').click();
  await btn('标记与纠正人物',page.locator('dialog[open]')).click();
  await dialog.getByLabel('新人物名称').fill('林然');
  await btn('保存标记',dialog).click();
  await dialog.waitFor({state:'hidden'});
  await nav('媒体空间');
  await btn('人物',wall).click();
  await btn('查看人物 林然').click();
  await wall.locator('.ph-files').getByText(movie.name).waitFor();
  assert.equal(await wall.locator('.ph-wall article').count(),0);
  await btn('编辑人物',wall).click();
  await dialog.getByLabel('人物名称').fill('林晓');
  await dialog.getByLabel('封面',{exact:true}).selectOption({index:1});
  await btn('保存',dialog).click();
  await dialog.waitFor({state:'hidden'});
  await btn('媒体库',wall).click();
  const copy={...movie,name:'媒体库里的片段.webm'};
  await upload('上传照片和视频',[image,copy]);
  await btn('查看照片 '+image.name).waitFor();
  await btn('查看视频 '+copy.name).waitFor();
  assert.equal(await wall.locator('.ph-wall article').count(),2);
  assert.equal(await wall.locator('video').count(),0,'浏览时间线时不要请求视频原件');
  const snapshot=await state(),file=snapshot.nodes.find(n=>n.name===movie.name),album=snapshot.nodes.find(n=>n.name===copy.name);
  assert.equal(file.media.source,album.photo.source);
  assert.deepEqual(file.media.people,album.photo.people);
  assert.equal(snapshot.mediaTools.video,false);
  await wall.getByLabel('媒体类型').selectOption('video');
  assert.equal(await wall.locator('.ph-wall article').count(),1);
  await btn('查看视频 '+copy.name).click();
  await page.waitForFunction(()=>document.querySelector('dialog.portable video')?.videoWidth===300);
  await btn('媒体详情',player).click();
  await dialog.getByText(/人物 · 林晓/).waitFor();
  const large=await page.addStyleTag({content:':root{font-size:24px!important}'});
  await page.setViewportSize(narrow);
  await reachable(btn('保存',dialog));
  await btn('标记与纠正人物',dialog).click();
  await reachable(btn('保存标记',dialog));
  await dialog.getByRole('button',{name:/1 · 林晓/}).click();
  await dialog.locator('select').first().selectOption('ignore');
  await btn('保存标记',dialog).click();
  await dialog.waitFor({state:'hidden'});
  assert((await state()).nodes.filter(n=>n.name.endsWith('.webm')).every(n=>(n.media||n.photo).people.length===0));
  await btn('视频详情 '+copy.name).click();
  await btn('标记与纠正人物',dialog).click();
  await dialog.getByRole('button',{name:/1 · 已忽略/}).click();
  await dialog.locator('select').first().selectOption('restore');
  await btn('保存标记',dialog).click();
  await dialog.waitFor({state:'hidden'});
  await btn('人物',wall).click();
  await btn('查看人物 林晓',wall).click();
  await wall.locator('.ph-files summary').click();
  await reachable(btn('打开所在位置',wall));
  await reachable(btn('在全部空间搜索此人',wall));
  await large.evaluate(el=>el.remove());
  await page.setViewportSize(wide);
  await btn('在全部空间搜索此人',wall).click();
  const row=id=>page.locator('.results tr[data-node="'+id+'"]');
  const scope=page.locator('.scope').getByLabel('所属空间');
  await row(file.id).locator('mark',{hasText:'林晓'}).waitFor();
  await row(album.id).locator('mark',{hasText:'林晓'}).waitFor();
  for(const [space,visible,absent] of [['files',file,album],['photos',album,file]]){
    await scope.selectOption(space);
    await row(visible.id).waitFor();
    assert.equal(await row(absent.id).count(),0);
    await row(visible.id).press('Enter');
    await player.locator('video').waitFor();
    await btn('关闭',player).click();
    assert.equal(await scope.inputValue(),space)
  }
  await btn('打开所在位置 '+copy.name).click();
  await wall.locator('[data-node="'+album.id+'"]:focus').waitFor();
  await nav('管理员');
  await btn('媒体索引').click();
  await page.setViewportSize(narrow);
  await reachable(btn('开启视频语音'));
  await btn('开启视频语音').click();
  await btn('关闭视频语音').click();
  await btn('开启视频语音').waitFor();
  await btn('关闭拍摄信息').click();
  await btn('清除拍摄信息索引').click();
  const confirm=page.locator('.photo-ops dialog[open]');
  await reachable(btn('取消',confirm));
  await btn('取消',confirm).click();
  const disabled=await state();
  assert.equal(disabled.photoSettings.speech,false);
  assert.equal(disabled.photoSettings.meta,false);
  assert(disabled.photoStats.meta.count>0,'关闭或取消清除不能删除已生成的索引');
  await btn('开启拍摄信息').click();
  await btn('关闭拍摄信息').waitFor();

  // The same missing decoder affects both copies, but one task retries both.
  await page.goto(url+'/#tasks/index');
  const textStatus=page.locator('section.card').filter({has:page.getByRole('heading',{name:'文字索引',exact:true})});
  await textStatus.getByText(/失败 1$/).waitFor();
  const failedVideo=page.locator('.index-kind').filter({hasText:'图片与视频文字'}).filter({hasText:'重试'});
  await failedVideo.getByText(/包含相同内容的 2 个项目/).waitFor();

  // Feed the viewer two deterministic sampled regions. Only this read-only
  // fixture bypasses inference; the player still streams the uploaded WebM.
  await page.setViewportSize(wide);
  await page.goto('about:blank');
  await page.route('**/api/state',async route=>{
    const response=await route.fetch(),json=await response.json();
    json.photoSettings.faces=true;
    for(const n of json.nodes){
      const p=n.media||n.photo;
      if(!p?.video)continue;
      p.index.faces='ready';
      p.faces=[.1,.3].map((time,i)=>({id:i+1,person:p.people[0],time,
        manual:false,ignored:false,box:[.15,.12,.22,.3]}))
    }
    await route.fulfill({response,json})
  });
  await page.goto(url);
  await page.locator('.topbar input[type=search]').fill('林晓');
  await btn('提取失败 1 项').waitFor();
  for(const item of [file,album]){
    await row(item.id).getByText('命中时间',{exact:true}).waitFor();
    await row(item.id).press('Enter');
    const seek=target=>page.waitForFunction(t=>{
      const el=document.querySelector('dialog.portable video');
      return el&&!el.seeking&&Math.abs(el.currentTime-t)<.01
    },target);
    await seek(.1);
    await btn('下一处',player).click();
    await seek(.3);
    await btn('标记与纠正人物',player).click();
    await dialog.getByRole('button',{name:/2 · 林晓/}).click();
    await dialog.locator('.ph-review svg rect').waitFor();
    await btn('取消',dialog).click()
  }
  assert.deepEqual(errors,[]);
  console.log('媒体界面通过，独立视频、人物跨空间纠正与搜索、文件归属、窄屏滚动和关闭保留索引')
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
