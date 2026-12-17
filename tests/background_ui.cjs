// Independent pages keep the main UI suite's folder, account and viewport intact.
const assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');

module.exports=async ({page,url})=>{
  const admin=await page.context().browser().newPage({storageState:await page.context().storageState()});
  const member=await page.context().browser().newPage();
  const errors=[];
  for(const tab of [admin,member]){
    tab.setDefaultTimeout(8500);
    tab.on('pageerror',e=>errors.push(e.message))
  }
  const state=async tab=>(await tab.request.get(url+'/api/state')).json();
  const act=async(tab,action,fields)=>{
    const response=await tab.request.post(url+'/api/action',{
      headers:{'X-Drive':'1'},data:{action,key:randomUUID(),...fields}
    });
    const result=await response.json();
    assert.equal(response.status(),200,action+' '+result.error);
    return result
  };
  const btn=(scope,name)=>scope.getByRole('button',{name,exact:true});
  const panel=tab=>tab.locator('section').filter({has:tab.getByRole('heading',{name:'后台索引',exact:true})});
  const mine=panel(member),site=panel(admin);
  const docs=mine.locator('.line-between',{hasText:'文档正文'});
  const settings=()=>btn(admin.locator('.admin-tabs').first(),'后台索引').click();
  const openMine=async()=>{
    await btn(member.locator('.sidebar'),'任务与记录').click();
    await btn(member,'后台索引').click();
  };
  const narrow={width:348,height:338};
  const reachable=async button=>{
    await button.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    assert(await button.evaluate(el=>{
      const box=el.getBoundingClientRect(),target=document.elementFromPoint(box.x+box.width/2,box.y+box.height/2);
      return el.contains(target)&&el.closest('.main').scrollTop>0&&document.documentElement.scrollWidth===innerWidth
    }),'窄屏滚动后应能直接点击 '+await button.innerText())
  };
  const account={name:'tasks-'+randomUUID(),password:randomUUID()};
  const before=(await state(admin)).background;
  let user;
  try{
    await act(admin,'addUser',{...account,quota:100000000});
    await act(member,'login',account);
    user=(await state(member)).user;
    await member.goto(url);
    await openMine();
    assert.equal(await member.locator('.admin-tabs').count(),0);
    await btn(mine,'暂停全部索引').click();
    await mine.getByText('已暂停全部后台索引',{exact:true}).waitFor();
    await member.reload();
    await btn(mine,'继续全部索引').waitFor();
    await docs.getByText('已暂停',{exact:true}).waitFor();

    // A saved file remains pending despite reloads and a live tasks page.
    await btn(member.locator('.sidebar'),'我的文件').click();
    const chooser=member.waitForEvent('filechooser');
    await btn(member,'上传').click();
    const name='等待索引.txt';
    await (await chooser).setFiles({name,mimeType:'text/plain',buffer:Buffer.from(randomUUID())});
    await member.locator('.filename',{hasText:name}).waitFor();
    await openMine();
    const waitFor=async phase=>{
      const deadline=Date.now()+10000;
      for(;;){
        const snapshot=await state(member);
        const item=snapshot.nodes.find(n=>n.name===name);
        if(item?.index===phase&&(snapshot.background.personal.documents||0)===(phase==='pending'?1:0))return;
        assert(Date.now()<deadline,'等待文档状态 '+phase+'，实际为 '+item?.index);
        await member.waitForTimeout(100)
      }
    };
    await waitFor('pending');
    await admin.setViewportSize(narrow);
    await admin.goto(url+'/#admin/0');
    await settings();
    const values={workers:2,delay:500,memory:512,retry:1};
    const config=async (limits,save)=>{
      for(const [key,title] of Object.entries({workers:'并行处理',delay:'任务间隔',memory:'分析内存预算',retry:'失败后自动重试'})){
        const field=site.locator('label',{hasText:title}).locator('select');
        if(save)await field.selectOption(String(limits[key]));
        else assert.equal(await field.inputValue(),String(limits[key]))
      }
      if(save){
        await reachable(btn(site,'保存资源设置'));
        await btn(site,'保存资源设置').click();
        await site.getByText('已保存索引资源设置',{exact:true}).waitFor();
        assert.deepEqual((await state(admin)).background.limits,limits)
      }
    };
    await config(values,true);
    await admin.reload();
    await site.waitFor();
    await config(values,false);
    await btn(site,'恢复默认值').click();
    await config(before.defaults,false);
    assert.deepEqual((await state(admin)).background.limits,values);
    await btn(site,'撤销修改').click();
    await config(values,false);

    // A second administrator's saved settings invalidate, never replace,
    // the draft being edited on this page.
    await site.locator('[data-setting="分析内存预算"] select').selectOption('2048');
    await btn(admin.locator('.admin-tabs').first(),'概览').click();
    await admin.locator('.admin-heading',{hasText:'后台索引 · 1 项待保存'}).waitFor();
    await settings();
    await config({...values,memory:2048},false);
    const other={...values,retry:3};
    await act(page,'indexLimits',{global:true,limits:other,previous:values});
    await btn(site,'暂停全部索引').click();
    await btn(site,'重新读取').waitFor();
    await config({...values,memory:2048},false);
    assert(await btn(site,'保存资源设置').isDisabled());
    await btn(site,'重新读取').click();
    await site.getByText('已读取最新设置。',{exact:true}).waitFor();
    await config(other,false);
    await btn(site,'继续全部索引').click();
    await btn(site,'暂停全部索引').waitFor();
    await config(before.limits,true);

    await btn(site,'暂停文档正文').click();
    await btn(site,'继续文档正文').waitFor();
    await member.setViewportSize(narrow);
    await btn(member.locator('.heading'),'刷新').click();
    await docs.getByText('管理员已暂停').waitFor();
    await reachable(btn(mine,'继续全部索引'));
    await btn(mine,'继续全部索引').click();
    await btn(mine,'暂停全部索引').waitFor();
    await docs.getByText('管理员已暂停').waitFor();
    await waitFor('pending');
    await btn(mine,'暂停文档正文').click();
    await btn(mine,'继续文档正文').waitFor();
    await btn(site,'继续文档正文').click();
    await btn(site,'暂停文档正文').waitFor();
    await member.reload();
    await docs.getByText('已暂停',{exact:true}).waitFor();
    await waitFor('pending');
    await btn(mine,'继续文档正文').click();
    await btn(mine,'暂停文档正文').waitFor();
    await waitFor('ready');
    await btn(member.locator('.heading'),'刷新').click();
    await docs.getByText('待处理 0 · 失败 0').waitFor();
    await btn(admin.locator('.admin-tabs').first(),'管理记录').click();
    for(const label of ['保存索引资源设置','调整全站索引暂停状态']){
      await admin.getByRole('cell',{name:label,exact:true}).first().waitFor();
    }
    assert.deepEqual(errors,[]);
    console.log('浏览器验证通过：个人和全站索引暂停互不覆盖、上传后等待与恢复、资源设置持久化、窄屏滚动。');
  }finally{
    await member.context().close();
    await admin.context().close();
    const after=(await state(page)).background;
    if(!!after.site.all!==!!before.site.all){
      await act(page,'indexPause',{global:true,category:'all',paused:!!before.site.all})
    }
    if(!!after.site.documents!==!!before.site.documents){
      await act(page,'indexPause',{global:true,category:'documents',paused:!!before.site.documents})
    }
    if(Object.keys(before.limits).some(k=>after.limits[k]!==before.limits[k])){
      await act(page,'indexLimits',{global:true,limits:before.limits,previous:after.limits})
    }
    if(user){
      await act(page,'editUser',{id:user.id,quota:user.quota,disabled:true,previous:{quota:user.quota,disabled:false}});
      await act(page,'deleteUser',{id:user.id,name:account.name})
    }
  }
};
