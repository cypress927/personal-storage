// Run in the disposable UI test instance, with both index types enabled.
// A separate login keeps the main test account's files and preferences intact.
const assert = require('node:assert/strict');
const {randomUUID}=require('node:crypto');

module.exports=async ({page:admin,url})=>{
  const page=await admin.context().browser().newPage({viewport:{width:1376,height:892}});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(8500);
  const post=async(path,data,client=page.request)=>{
    const r=await client.post(url+path,{data,headers:{'X-Drive':'1'}});
    const result=await r.json();
    assert.equal(r.status(),200,path+' '+result.error);
    return result
  };
  const act=(action,body,client)=>post('/api/action',{action,key:randomUUID(),...body},client);
  const upload=async(name,bytes,parent=0)=>{
    const task=await act('createUpload',{parent,name,size:bytes.length,autoSave:false});
    await post('/api/part?id='+task.id+'&offset=0',bytes);
    const ready=await act('finishUpload',{id:task.id});
    return (await act('saveUpload',{id:task.id,rev:ready.rev})).node
  };
  const btn=(scope,name)=>scope.getByRole('button',{name,exact:true});
  const search=page.locator('.topbar input[type=search]');
  const row=id=>page.locator('.results [data-node="'+id+'"]');
  const portable=page.locator('dialog.portable[open]');
  const viewer=page.locator('dialog.ph-dialog[open]');
  const checkCenter=async(selector,[x,y,w,h],rotated=false)=>{
    const left=x+w/2,top=y+h/2;
    await page.waitForFunction(({selector,cx,cy})=>{
      const frame=document.querySelector(selector);
      const img=frame?.querySelector('img')?.getBoundingClientRect();
      const rect=(frame?.querySelector('.ocr-current')||frame?.querySelector('.ocr-region'))?.getBoundingClientRect();
      return img?.width>0&&rect?.width>0&&Math.abs(rect.left+rect.width/2-img.left-cx*img.width)<1.5
        && Math.abs(rect.top+rect.height/2-img.top-cy*img.height)<1.5
    },{selector,cx:rotated?1-top:left,cy:rotated?left:top})
  };
  try {
    const account={name:'preview-'+randomUUID(),password:randomUUID()};
    await act('addUser',{...account,quota:100000000},admin.request);
    await act('login',account);
    const image=Buffer.from(await page.evaluate(()=>{
      const c=document.createElement('canvas');
      c.width=1280;c.height=600;
      const ctx=c.getContext('2d');
      ctx.fillStyle='white';ctx.fillRect(0,0,c.width,c.height);
      ctx.fillStyle='black';ctx.font='bold 96px Arial';
      ctx.fillText('ATLAS',85,142);
      ctx.fillText('ATLAS',830,504);
      return c.toDataURL().split(',')[1]
    }),'base64');
    const file=await upload('ticket.png',image);
    const photo=await upload('map.png',image,-1);
    const second=await upload('second-photo.png',image,-1);
    const text=await upload('notes.txt',Buffer.from('日记 🗺\n'.repeat(100)+'<em>atLas</em>\n'+'notes\n'.repeat(100)+'ATLAS'));
    await page.setContent('<h1 style="break-after:page">Start</h1><h1>ATLAS</h1>');
    const pdf=await upload('report.pdf',await page.pdf({format:'A4'}));
    const nodes=[file,photo,second,text,pdf];
    // No drive tab open at this point. Indexing must proceed independently.
    const deadline=Date.now()+60000;
    for(;;){
      const state=await (await page.request.get(url+'/api/state')).json();
      const items=state.nodes.filter(n=>nodes.includes(n.id));
      if(items.length===nodes.length&&items.every(n=>n.index==='ready'))break;
      assert(Date.now()<deadline,'等待索引超时 '+JSON.stringify(items.map(n=>[n.name,n.index,n.indexError])));
      await page.waitForTimeout(250)
    }
    const query=highlight=>post('/api/search',{terms:[{value:'atlas',match:'contains',highlight}]});
    const found=(await query(true)).find(r=>r.id===file);
    assert.equal(found.boxes.length,2);
    assert(found.boxes[0][0]<.25&&found.boxes[1][0]>.5);
    for(const [mode,box] of [['prefix',0],['suffix',1]]){
      const hits=await post('/api/search',{terms:[{value:'atlas',match:mode}]});
      assert.deepEqual(hits.find(r=>r.id===file).boxes,[found.boxes[box]])
    }
    const negative=(await query(false)).find(r=>r.id===file);
    assert(!negative.boxes?.length);
    await page.goto(url);
    await search.fill('ticket');
    await row(file).click();
    assert.equal(await page.locator('.details .ocr-region').count(),0);
    await btn(page.locator('.details'),'关闭详情').click();
    await search.fill('atlas');
    await checkCenter('.results tr[data-node="'+file+'"]',found.boxes[0]);
    await page.locator('.view-toggle button[title="网格"]').click();
    await page.locator('.tile').first().waitFor();
    await row(file).locator('.ocr-region').nth(1).waitFor();
    await checkCenter('.results .tile[data-node="'+file+'"]',found.boxes[0]);
    await row(file).click();
    await checkCenter('.details .preview',found.boxes[0]);
    await btn(page.locator('.details'),'预览').click();
    await checkCenter('.portable-canvas',found.boxes[0]);
    await btn(portable,'下一处').click();
    await btn(portable,'定位放大').click();
    await btn(portable,'右转').click();
    await checkCenter('.portable-canvas',found.boxes[1],true);
    await page.setViewportSize({width:348,height:338});
    await checkCenter('.portable-canvas',found.boxes[1],true);
    await btn(portable,'隐藏高亮').click();
    assert.equal(await portable.locator('.ocr-region').count(),0);
    await btn(portable,'显示高亮').click();
    await btn(portable,'上一处').click();
    await portable.locator('.ocr-current').waitFor();
    assert(await portable.evaluate(d=>d.scrollWidth<=d.clientWidth+1));
    await btn(portable,'关闭').click();
    await page.setViewportSize({width:1376,height:892});
    await row(text).press('Enter');
    await portable.locator('mark.text-current').waitFor();
    assert.equal(await portable.locator('pre em').count(),0);
    assert.equal(await portable.locator('mark.text-current').textContent(),'atLas');
    await btn(portable,'下一处').click();
    assert.equal(await portable.locator('mark.text-current').textContent(),'ATLAS');
    assert(await portable.locator('pre').evaluate(n=>n.scrollTop>0));
    await btn(portable,'关闭').click();
    await row(pdf).press('Enter');
    await portable.locator('.pdf-match mark').waitFor();
    assert.equal(await portable.locator('input[aria-label="PDF 页码"]').inputValue(),'2');
    assert.match(await portable.locator('iframe').getAttribute('src'),/#page=2$/);
    await btn(portable,'关闭').click();
    const resultsUrl=page.url();
    await row(photo).press('Enter');
    await checkCenter('.ph-frame',found.boxes[0]);
    await btn(viewer,'下一项').click();
    await viewer.getByText('second-photo.png',{exact:false}).first().waitFor();
    await viewer.locator('.ocr-region').nth(1).waitFor();
    await checkCenter('.ph-frame',found.boxes[0]);
    await btn(viewer,'上一项').click();
    await viewer.locator('.ocr-current').waitFor();
    await page.setViewportSize({width:346,height:340});
    await btn(viewer,'下一处').click();
    await btn(viewer,'定位放大').click();
    assert(await viewer.evaluate(d=>d.scrollWidth<=d.clientWidth+1));
    await btn(viewer,'关闭媒体面板').click();
    assert.equal(page.url(),resultsUrl,'从搜索预览照片时不离开结果页');
    await row(photo).locator('.ocr-region').first().waitFor();
    assert.deepEqual(errors,[]);
    const {user}=await (await page.request.get(url+'/api/state')).json();
    await act('editUser',{id:user.id,quota:user.quota,disabled:true,previous:{quota:user.quota,disabled:false}},admin.request);
    await act('deleteUser',{id:user.id,name:account.name},admin.request);
    console.log('浏览器验证通过：图片文字多处命中、缩放旋转、窄屏、跨空间、预览和 PDF 跳页。');
  }finally{
    await page.context().close()
  }
};
