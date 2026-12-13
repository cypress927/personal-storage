const assert = require("node:assert/strict");
const {randomUUID, createHash} = require("node:crypto");

const digest = data => createHash("sha256").update(data).digest("hex");

// The generated ZIP starts with two stored entries. Check these with Node's
// hash implementation independently of the browser's selective importer.
function inspect(zip) {
  let at=0;
  const first=name=>{
    assert.equal(zip.readUInt32LE(at),0x04034b50);
    assert.equal(zip.readUInt16LE(at+8),0);
    const len=zip.readUInt32LE(at+22);
    const n=zip.readUInt16LE(at+26), extra=zip.readUInt16LE(at+28);
    assert.equal(zip.subarray(at+30,at+30+n).toString(),name);
    at+=30+n+extra;
    const data=zip.subarray(at,at+len);
    at+=len;
    return data;
  };
  const meta=first("manifest.json");
  assert.equal(first("manifest.sha256").toString().trim(),digest(meta)+"  manifest.json");
  return JSON.parse(meta);
}

module.exports=async({page,url})=>{
  const api=page.request;
  const headers={"X-Drive":"1"};
  async function post(path,data,expected=200,client=api) {
    const result=await client.post(url+path,{headers,data});
    const body=await result.json();
    assert.equal(result.status(),expected,path+" "+JSON.stringify(body).slice(0,200));
    return body;
  }
  const action=(action,data,client)=>post("/api/action",{action,key:randomUUID(),...data},200,client);
  const state=async()=>await (await api.get(url+"/api/state")).json();
  const node=async id=>(await state()).nodes.find(f=>f.id===id);
  const upload=async(name,data,target)=>{
    const task=await action("createUpload",{name,size:data.length,parent:0,target:target?.id||0,target_rev:target?.rev||0});
    const part=await api.post(url+"/api/part?id="+task.id+"&offset=0",{headers,data});
    assert.equal(part.status(),200);
    const ready=await action("finishUpload",{id:task.id});
    const saved=await action("saveUpload",{id:task.id,rev:ready.rev});
    return node(saved.node);
  };
  const preview=f=>post("/api/portable/preview",{version:f.current});
  const old=await upload("样本导出.txt",Buffer.from("可选历史版"));
  const text=Buffer.from("导入后逐字节一致。<em>纯文本</em>");
  const current=await upload(old.name,text,old);
  assert.equal((await preview(current)).text,text.toString());
  const big=await upload("大块数据.bin",Buffer.alloc(1050700,0x7a));
  const image=await upload("旋转测试.png",Buffer.from(
    "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"+
    "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082","hex"));
  const selected=[current,big].map(({id,rev})=>({id,rev}));
  await post("/api/portable/export",{items:[old],versions:"all"},409);
  const historyRequest={key:randomUUID(),items:selected,versions:"history"};
  const history=await post("/api/portable/export",historyRequest);
  assert.deepEqual(await post("/api/portable/export",historyRequest),history);
  const link=(ticket,n=1)=>url+"/api/portable/download?ticket="+ticket+"&part="+n;
  const release=ticket=>post("/api/portable/release",{ticket});
  const hx=await (await api.get(link(history.ticket))).body();
  const historyMeta=inspect(hx);
  assert.deepEqual(historyMeta.entries.map(r=>r.version),[old.current]);
  assert.equal(historyMeta.account,undefined);
  await release(history.ticket);
  await release(history.ticket);
  assert.equal((await api.get(link(history.ticket))).status(),409);
  const archive=await upload("目录测试.zip",hx);
  const listing=await preview(archive);
  assert.equal(listing.kind,"zip");
  assert(listing.entries.some(r=>r.path===historyMeta.entries[0].path));
  const bundle=await post("/api/portable/export",{personal:true,versions:"current"});
  const meta=inspect(await (await api.get(link(bundle.ticket))).body());
  assert.equal(meta.account.name,(await state()).user.name);
  assert.equal(meta.account.password,undefined);
  const browser=page.context().browser();
  const guest=await browser.newContext();
  try {
    const credentials={name:"guest-"+randomUUID(),password:randomUUID()};
    await action("addUser",{...credentials,quota:10000000});
    await action("login",credentials,guest.request);
    await post("/api/portable/preview",{version:current.current},409,guest.request);
    await post("/api/portable/export",{items:selected,versions:"all"},409,guest.request);
    assert.equal((await guest.request.get(link(bundle.ticket))).status(),409);
  } finally {
    await guest.close();
    await release(bundle.ticket);
  }

  await page.goto(url);
  const dialog=page.locator("dialog.portable[open]");
  const btn=(name,scope=dialog)=>scope.getByRole("button",{name,exact:true});
  const openPreview=async name=>{
    await page.locator(".filename",{hasText:name}).first().dblclick();
    await dialog.waitFor();
  };
  await openPreview(current.name);
  await dialog.locator("pre").waitFor();
  assert.equal(await dialog.locator("pre").textContent(),text.toString());
  assert.equal(await dialog.locator("pre em").count(),0);
  await btn("关闭").click();
  await openPreview(image.name);
  await btn("右转").click();
  await btn("放大").click();
  await page.waitForFunction(()=>document.querySelector(".portable-canvas img")?.style.transform.includes("90deg"));
  await dialog.getByText("125%").waitFor();
  await btn("关闭").click();
  await openPreview(archive.name);
  await dialog.getByText("manifest.json",{exact:true}).waitFor();
  await btn("关闭").click();

  await page.reload();
  for(const f of [current,big])await page.locator('input[aria-label="选择 '+f.name+'"]').check();
  await btn("导出文件",page.locator(".toolbar")).click();
  await dialog.locator("select").first().selectOption("all");
  await dialog.locator("select").last().selectOption("1");
  await btn("生成导出包").click();
  const parts=dialog.locator(".portable-list a");
  await parts.nth(1).waitFor();
  const files=[];
  for(const part of await parts.all()){
    const response=await api.get(url+await part.getAttribute("href"));
    assert.equal(response.status(),200);
    const name=response.headers()["content-disposition"].match(/filename="([^"]+)"/)[1];
    files.push({name,mimeType:"application/octet-stream",buffer:await response.body()});
  }
  assert.equal(files.length,2);
  assert.equal(files[0].buffer.length,1048576);
  const packed=Buffer.concat(files.map(f=>f.buffer));
  const all=inspect(packed);
  assert.equal(all.entries.length,3);
  assert.equal(all.entries.find(r=>r.version===current.current).sha256,digest(text));
  await btn("释放并关闭").click();
  for(const f of [current,big])await page.locator('input[aria-label="选择 '+f.name+'"]').uncheck();
  await btn("导入导出包",page).click();
  const input=dialog.locator("input[type=file]");
  await input.setInputFiles(files[1]);
  await dialog.locator(".error",{hasText:"缺卷"}).waitFor();
  const corrupted=Buffer.from(packed);
  const marker=corrupted.indexOf(text);
  assert(marker>0);
  corrupted[marker]^=1;
  await input.setInputFiles({name:"corrupted.zip",mimeType:"application/zip",buffer:corrupted});
  await dialog.getByText("清单校验通过。导入前将逐项核对 SHA-256。").waitFor();
  await btn("为同名项编号").click();
  await btn("确认导入").click();
  await dialog.locator(".error",{hasText:"未通过 SHA-256 校验"}).waitFor();
  const before=await state();
  await input.setInputFiles([...files].reverse());
  await dialog.locator(".portable-line.conflict").first().waitFor();
  await dialog.locator(".portable-line",{hasText:big.name}).locator("input[type=checkbox]").uncheck();
  await btn("为同名项编号").click();
  assert.equal((await state()).uploads.length,before.uploads.length);
  await btn("确认导入").click();
  await dialog.waitFor({state:"hidden"});
  await page.locator(".filename",{hasText:"样本导出 (2).txt"}).waitFor();
  const after=await state();
  const imported=after.nodes.find(f=>f.name==="样本导出 (2).txt");
  assert.deepEqual(await (await api.get(url+"/api/download?version="+imported.current)).body(),text);
  assert.equal(after.nodes.length,before.nodes.length+1);
  assert.equal(after.nodes.find(f=>f.id===current.id).current,current.current);
  console.log("浏览器验证通过：文本、图片、ZIP 预览，授权、版本范围、分卷、清单、损坏阻断及冲突导入");
};
