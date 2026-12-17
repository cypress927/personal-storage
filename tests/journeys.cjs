// A separate account keeps destructive confirmations and privacy checks
// independent of the sample library used by the rest of the suite.
const assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
module.exports=async({page:owner,url,shot})=>{
  const page=await owner.context().browser().newPage({viewport:{width:1280,height:820}});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(6000);
  const account={name:'夏宁',password:randomUUID()};
  const action=async(client,action,data)=>{
    const response=await client.request.post(url+'/api/action',{
      headers:{'X-Drive':'1'},data:{key:randomUUID(),action,...data}
    });
    const result=await response.json();
    assert.equal(response.status(),200,action+' · '+result.error);
    return result;
  };
  const state=async()=>await (await page.request.get(url+'/api/state')).json();
  const prefs=async()=>(await state()).user.prefs;
  const btn=(name,scope=page)=>scope.getByRole('button',{name,exact:true});
  const nav=name=>btn(name,page.locator('.sidebar nav')).click();
  const tabs=page.locator('.section-nav');
  const select=name=>btn(name,tabs).click();
  const dialog=page.locator('dialog[open]');
  const search=page.locator('.topbar input');
  const find=async title=>{
    await search.fill(title);
    await page.locator('.settings-matches button',{hasText:title}).first().click()
  };
  const confirm=async name=>{
    await btn(name,dialog).click();
    await dialog.waitFor({state:'hidden'})
  };
  let user;
  try {
    await action(owner,'addUser',{...account,quota:100000000});
    await action(page,'login',account);
    user=(await state()).user;
    const folder=await action(page,'mkdir',{parent:0,name:'旅行笔记'});
    const privacy={playback:false,recents:false,trackUsage:false};
    const kept={...privacy,places:[folder.id],recent:[folder.id],positions:{'1':28},
      views:[{id:randomUUID(),title:'出行资料',query:'旅行',scope:0,sort:'name',ascending:true}]};
    await action(page,'prefs',{previous:user.prefs,prefs:{...privacy,grid:true,details:false,uploadLimit:64}});
    for(const field of ['recent','places','views','positions']){
      await action(page,'profileData',{field,value:kept[field],previous:await prefs()})
    }
    await page.goto(url+'/#admin/0');
    await page.locator('.tile').waitFor();
    assert.equal(await btn('管理员').count(),0);
    await search.fill('新写入去重');
    await page.getByText('没有找到匹配的文件').waitFor();
    assert.equal(await page.locator('.settings-matches').count(),0);
    await find('上传限速');
    await page.locator('[data-setting=uploadLimit] input:focus').waitFor();
    assert.match(page.url(),/#settings\/upload$/);
    await page.goBack();
    await page.locator('.settings-matches button',{hasText:'上传限速'}).waitFor();
    assert.equal(await search.inputValue(),'上传限速');
    await page.goForward();
    const limit=page.locator('[data-setting=uploadLimit] input');
    await limit.fill('256');
    await action(page,'prefs',{previous:await prefs(),prefs:{uploadLimit:512}});
    await btn('刷新').click();
    await btn('重新读取').waitFor();
    assert.equal(await limit.inputValue(),'256');
    assert(await btn('保存限速').isDisabled());
    await btn('重新读取').click();
    assert.equal(await limit.inputValue(),'512');
    await select('记录与隐私');
    await page.reload();
    await page.locator('[data-setting=recents]').waitFor();
    assert.equal(await tabs.locator('[aria-current=page]').innerText(),'记录与隐私');
    await shot('privacy',page);
    await find('重置偏好');
    await page.locator('[data-setting=reset]:focus').waitFor();
    assert.equal(await dialog.count(),0,'搜索设置不应执行动作');
    await btn('重置偏好').click();
    await confirm('取消');
    assert.equal((await prefs()).uploadLimit,512);
    await btn('重置偏好').click();
    await confirm('重置偏好');
    assert.deepEqual(await prefs(),kept);
    await nav('整理与查找');
    await btn('出行资料').click();
    await page.locator('.results tr[data-node]').waitFor();
    await nav('整理与查找');
    await btn('移除视图').click();
    await dialog.getByText(/出行资料/).waitFor();
    await confirm('取消');
    await btn('出行资料').waitFor();
    await nav('空间');
    await select('占用分析');
    await page.goBack();
    await page.locator('.usage-options').waitFor();
    await page.goForward();
    await page.getByRole('heading',{name:'按目录分析'}).waitFor();
    await find('文件空间自动清理规则');
    await page.locator('h3.setting-target:focus').waitFor();
    await page.setViewportSize({width:320,height:240});
    await page.evaluate(()=>document.documentElement.style.fontSize='20px');
    await btn('更多',page.locator('.mobile-nav')).click();
    await btn('个人设置',page.locator('.page-scroll')).click();
    await select('记录与隐私');
    await btn('清空最近使用').click();
    const extra=await action(page,'mkdir',{parent:0,name:'另一个页面'});
    kept.recent.push(extra.id);
    await action(page,'profileData',{previous:await prefs(),field:'recent',value:kept.recent});
    await btn('清空最近使用',dialog).click();
    await dialog.getByRole('alert').filter({hasText:'已重新读取'}).waitFor();
    await dialog.getByText(/2 条最近使用记录/).waitFor();
    assert.deepEqual(await prefs(),kept);
    await confirm('清空最近使用');
    kept.recent=[];
    assert.deepEqual(await prefs(),kept);
    assert(await btn('清空最近使用').isDisabled());
    await btn('清空播放进度').click();
    await confirm('清空播放进度');
    kept.positions={};
    assert.deepEqual(await prefs(),kept);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
    await btn('任务与记录',page.locator('.mobile-nav')).click();
    for(const title of ['文件任务','后台索引','操作记录','上传空间']){
      await select(title);
      assert.equal(await tabs.locator('[aria-current=page]').getAttribute('aria-label'),title);
      assert(await tabs.evaluate(t=>t.scrollWidth<=t.clientWidth+1));
    }
    assert.deepEqual(errors,[]);
    console.log('浏览器验证通过，普通账号权限、设置定位、后退与刷新、偏好重置、分别清空记录以及小窗口分区');
  } finally {
    try {
      if(user){
        await action(owner,'editUser',{id:user.id,quota:user.quota,disabled:true,previous:{quota:user.quota,disabled:false}});
        await action(owner,'deleteUser',{id:user.id,name:account.name})
      }
    }finally{await page.close()}
  }
};
