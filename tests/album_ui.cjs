const assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');

// Reuse the media test's real WebM and PNG. The originals and uploads below
// have identical bytes, but only the chosen library entries belong to an album.
module.exports=async({page,btn,nav,wall,dialog,player,upload,image,movie,state,reachable})=>{
  const from='沿途记录',to='旅途精选';
  const photo={...image,name:'沿途照片.png'},video={...movie,name:'沿途片段.webm'};
  const dropped='拖入的照片.png';
  const click=name=>btn(name,wall).click();
  const submit=async name=>{
    await btn(name,dialog).click();
    await dialog.waitFor({state:'hidden'});
  };
  const create=async name=>{
    await click('新建相册');
    await dialog.getByLabel('相册名称').fill(name);
    await submit('创建相册');
    await btn('从媒体库添加',wall).waitFor();
    assert.equal(await wall.locator('.ph-wall article').count(),0);
  };
  const open=async name=>{
    await click('所有相册');
    await click('打开相册 '+name);
  };
  const chooseTarget=async action=>{
    await dialog.getByLabel('目标相册').selectOption({label:to});
    await submit(action);
  };
  const select=(kind,name,scope=wall)=>scope.getByLabel('选择'+kind+' '+name,{exact:true});
  const entry=(snapshot,name)=>snapshot.nodes.find(n=>n.photo&&n.name===name);
  const membership=(snapshot,name,...albums)=>{
    const item=entry(snapshot,name);
    assert(item&&!item.trash,name+' 的原件应保留在媒体库');
    assert.deepEqual(new Set(item.photo.albums),new Set(albums),name+' 的相册不符');
  };
  const deleteElsewhere=async album=>{
    const response=await page.request.post(new URL('/api/action',page.url()).href,{
      headers:{'X-Drive':'1'},data:{action:'photoAlbum',id:album.id,rev:album.rev,delete:true,key:randomUUID()}
    });
    assert(response.ok(),await response.text());
  };

  await nav('媒体空间');
  await click('媒体库');
  const before=await state(),libraryVideo=before.nodes.find(n=>n.photo?.video);
  await click('相册');
  await create(to);
  await click('所有相册');
  await create(from);
  await upload('上传到本相册',[photo,video]);
  await btn('查看照片 '+photo.name,wall).waitFor();
  await btn('查看视频 '+video.name,wall).waitFor();

  // Do not let the transfer finish until another album is open.
  let release,saved;
  const gate=new Promise(resolve=>{release=resolve});
  const part=/\/api\/part\?/;
  await page.route(part,async route=>{await gate;await route.continue()},{times:1});
  try{
    const uploading=page.waitForRequest(part);
    await wall.evaluate((el,{name,bytes})=>{
      const dataTransfer=new DataTransfer();
      dataTransfer.items.add(new File([new Uint8Array(bytes)],name,{type:'image/png'}));
      el.dispatchEvent(new DragEvent('drop',{dataTransfer,bubbles:true,cancelable:true}));
    },{name:dropped,bytes:[...image.buffer]});
    await uploading;
    await open(to);
    saved=page.waitForResponse(async response=>
      response.url().endsWith('/api/state')&&response.ok()&&!!entry(await response.json(),dropped));
  }finally{release()}
  await saved;
  await open(from);
  await btn('查看照片 '+dropped,wall).waitFor();
  const uploaded=await state();
  const source=uploaded.albums.find(a=>a.name===from).id,target=uploaded.albums.find(a=>a.name===to).id;
  assert.equal(uploaded.nodes.length,before.nodes.length+3);
  assert.equal(uploaded.user.used,before.user.used+2*image.buffer.length+movie.buffer.length);
  for(const name of [photo.name,video.name,dropped])membership(uploaded,name,source);
  membership(uploaded,image.name);
  membership(uploaded,libraryVideo.name);

  // The same keyword matches other library entries outside the open album.
  const query=page.locator('.topbar input[type=search]');
  const placeholder='在相册「'+from+'」中搜索';
  assert.equal(await query.getAttribute('placeholder'),placeholder);
  await btn('高级搜索').click();
  const filter=page.locator('dialog.search-editor[open]');
  await filter.getByText(placeholder,{exact:true}).waitFor();
  await btn('关闭',filter).click();
  await btn('以图搜图').click();
  const visual=page.locator('dialog.visual-picker[open]');
  await visual.getByText(placeholder,{exact:false}).waitFor();
  await btn('关闭以图搜图',visual).click();
  await query.fill('照片.png');
  const scope=page.getByLabel('相册范围');
  const rows=page.locator('.results tbody tr');
  const hit=page.locator('.results tr[data-node="'+entry(uploaded,photo.name).id+'"]');
  await hit.waitFor();
  assert.equal(await scope.inputValue(),String(source));
  assert.equal(await scope.locator('option:checked').innerText(),from);
  assert.equal(await rows.count(),2);
  await hit.getByRole('checkbox').check();
  await btn('移入回收站',page.locator('.toolbar')).click();
  const trash=page.locator('dialog[open]');
  await trash.getByText(/将回收所选的媒体库原件.*从相册移除/).waitFor();
  await btn('取消',trash).click();
  await btn('添加到相册',page.locator('.toolbar')).click();
  await chooseTarget('添加');
  membership(await state(),photo.name,source,target);
  await btn('退出搜索').click();
  await btn('查看照片 '+dropped,wall).waitFor();
  assert.equal(await query.getAttribute('placeholder'),placeholder);
  await query.fill('照片.png');
  await scope.selectOption('0');
  assert.equal(await query.getAttribute('placeholder'),'在媒体空间中搜索');
  await page.locator('.results tr[data-node="'+entry(uploaded,image.name).id+'"]').waitFor();
  assert.equal(await rows.count(),3);
  await btn('退出搜索').click();
  await btn('查看照片 '+dropped,wall).waitFor();
  assert.equal(await query.getAttribute('placeholder'),placeholder);

  const wide=page.viewportSize();
  const large=await page.addStyleTag({content:':root{font-size:24px!important}'});
  await page.setViewportSize({width:320,height:240});
  await reachable(btn('从媒体库添加',wall));
  await click('从媒体库添加');
  assert(await select('照片',photo.name,dialog).isDisabled());
  const search=dialog.getByLabel('按文件名搜索');
  await search.fill(image.name);
  await select('照片',image.name,dialog).check();
  await search.fill(libraryVideo.name);
  await select('视频',libraryVideo.name,dialog).check();
  await btn('查看已选',dialog).click();
  assert.equal(await search.getAttribute('placeholder'),'在已选项目中搜索');
  assert.equal(await dialog.locator('.ph-picker input:checked').count(),2);
  await reachable(btn('添加',dialog));
  await submit('添加');
  await large.evaluate(el=>el.remove());
  await page.setViewportSize(wide);
  const added=await state();
  membership(added,image.name,source);
  membership(added,libraryVideo.name,source);
  assert.equal(added.nodes.find(n=>n.name===movie.name).space,'files');

  await click('查看照片 '+image.name);
  await btn('添加到相册',dialog).click();
  await chooseTarget('添加');
  await click('查看视频 '+libraryVideo.name);
  await btn('添加到相册',player).click();
  await chooseTarget('添加');

  // Move one new and one existing target member in a single operation.
  await select('照片',photo.name).check();
  await select('视频',video.name).check();
  await click('移动到其他相册');
  await dialog.getByLabel('目标相册').selectOption({label:to});
  // A concurrent cover change invalidates the confirmation. Neither side
  // may change until the user reviews and resubmits the same selection.
  const current=(await state()).albums.find(a=>a.id===target);
  const change=await page.request.post(new URL('/api/action',page.url()).href,{
    headers:{'X-Drive':'1'},data:{action:'photoAlbum',id:target,rev:current.rev,
      cover:entry(uploaded,image.name).id,key:randomUUID()}
  });
  assert(change.ok(),await change.text());
  await btn('移动',dialog).click();
  await btn('重新核对',dialog).waitFor();
  const stale=await state();
  membership(stale,photo.name,source,target);
  membership(stale,video.name,source);
  await btn('重新核对',dialog).click();
  await dialog.getByText(/已更新相册和所选项目/).waitFor();
  assert.equal(await dialog.getByLabel('目标相册').inputValue(),String(target));
  await submit('移动');
  const moved=await state();
  for(const item of [photo,video])membership(moved,item.name,target);
  for(const item of [image,libraryVideo])membership(moved,item.name,source,target);
  assert.equal(moved.albums.find(a=>a.id===target).cover,entry(moved,image.name).id);
  await open(to);
  await select('照片',image.name).check();
  await click('从相册移除');
  await submit('移除');
  const final=await state();
  membership(final,image.name,source);
  assert.equal(final.albums.find(a=>a.id===target).cover,null);
  assert.equal(final.user.used,uploaded.user.used);
  assert.equal(final.nodes.length,uploaded.nodes.length);
  await click('媒体库');
  await btn('查看照片 '+image.name,wall).waitFor();
  // Removing an upload destination while sending bytes must not cost a
  // second upload. The task survives a page reload, including its remedy.
  const orphan='需要重新选相册.png';
  await click('相册');
  await create('临时相册');
  const temp=(await state()).albums.find(a=>a.name==='临时相册');
  const live=page.locator('dialog.space-dialog[open]');
  await btn('添加实况照片').click();
  assert.equal(await live.getByLabel('目标相册').inputValue(),String(temp.id));
  await btn('取消',live).click();
  await page.route(part,async route=>{
    await deleteElsewhere(temp);
    await route.continue()
  },{times:1});
  await upload('上传到本相册',[{...image,name:orphan}]);
  await page.locator('.feedback.error').getByText(/已保存到媒体库，原相册已删除/).waitFor();
  const beforeRetry=await state();
  membership(beforeRetry,orphan);
  await page.goto(new URL('/#tasks/uploads',page.url()).href);
  await page.reload();
  const issue=page.locator('.task-row').filter({hasText:orphan});
  await btn('添加到相册',issue).click();
  await chooseTarget('添加');
  await issue.waitFor({state:'detached'});
  const retried=await state();
  membership(retried,orphan,target);
  assert.equal(retried.user.used,beforeRetry.user.used);
  assert.equal(retried.uploads.length,beforeRetry.uploads.length);
  // Before the server accepts an upload the file is still in the browser.
  // Explicitly update that queued intent instead of silently dropping it.
  await nav('媒体空间');
  await click('相册');
  await create('排队相册');
  const picking=page.waitForEvent('filechooser');
  await btn('上传到本相册').click();
  const picker=await picking;
  await deleteElsewhere((await state()).albums.find(a=>a.name==='排队相册'));
  const queued='等待选目标.png';
  await picker.setFiles({...image,name:queued});
  await page.locator('.feedback.error').getByText(/目标相册不可用/).waitFor();
  assert.equal((await state()).uploads.length,retried.uploads.length);
  await btn('上传空间',page.locator('.feedback')).click();
  await btn('仅保存到媒体库').click();
  await btn('继续排队').click();
  await page.locator('.record').getByText('已保存 · '+queued,{exact:true}).waitFor();
  const accepted=await state();
  assert.equal(accepted.uploads.length,retried.uploads.length+1);
  membership(accepted,queued);
  console.log('相册界面通过，定向上传、跨页拖放、范围搜索、窄屏多选、预览添加、移动和移除');
};
