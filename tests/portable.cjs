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
  // One second of silence in an 8 kHz mono PCM WAV.
  const audio=await upload("播放设置.wav",Buffer.concat([
    Buffer.from("52494646641f000057415645666d74201000000001000100401f0000401f00000100080064617461401f0000","hex"),
    Buffer.alloc(8000,128)
  ]));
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
  // Keep a real request pending so the intermediate state is observable
  // even on fast machines. The second attempt must still use this version.
  async function interruptPreview(match, open, status) {
    let fail;
    const pending=new Promise(resolve=>{fail=resolve});
    await page.route(match,async route=>{await pending;await route.abort()},{times:1});
    try {
      await open();
      await dialog.getByRole("status").filter({hasText:status}).waitFor();
      assert(await btn("关闭").isEnabled());
    } finally {fail()}
    await btn("重试预览").click();
  }
  await interruptPreview("**/api/portable/preview",()=>openPreview(current.name),"正在读取预览");
  await dialog.locator("pre").waitFor();
  assert.equal(await dialog.locator("pre").textContent(),text.toString());
  assert.equal(await dialog.locator("pre em").count(),0);
  await btn("关闭").click();
  // Keyboard opening bypasses the details thumbnail's network request.
  await interruptPreview(u=>u.pathname==="/api/download"&&u.searchParams.get("version")===String(image.current),
    ()=>page.locator('[data-node="'+image.id+'"]').press("Enter"),"正在加载图片");
  await btn("右转").click();
  await btn("放大").click();
  await page.waitForFunction(()=>document.querySelector(".portable-canvas img")?.style.transform.includes("90deg"));
  await dialog.getByText("125%").waitFor();
  const requestDownload=async link=>{
    const [item]=await Promise.all([page.waitForEvent("download"),link.click()]);
    assert.equal(await item.failure(),null);
    await item.delete();
  };
  await requestDownload(dialog.getByRole("link",{name:"下载原件"}));
  await dialog.getByRole("status").filter({hasText:"已请求下载"}).waitFor();
  await btn("关闭").click();
  await openPreview(archive.name);
  await dialog.getByText("manifest.json",{exact:true}).waitFor();
  await btn("关闭").click();

  await openPreview(audio.name);
  await page.waitForFunction(()=>document.querySelector("dialog.portable audio")?.readyState>=1);
  const playback=dialog.getByRole("checkbox",{name:"记录播放进度"});
  const previous=await playback.isChecked();
  let finish;
  const waiting=new Promise(resolve=>{finish=resolve});
  const rejectSetting=async route=>{
    const body=route.request().postDataJSON();
    if(body.action!=="prefs"||!!body.prefs.playback===previous)return route.continue();
    await waiting;
    await route.fulfill({status:409,json:{error:"播放设置未保存"}});
  };
  await page.route("**/api/action",rejectSetting);
  try {
    await playback.click();
    await dialog.getByRole("status").filter({hasText:"正在保存"}).waitFor();
    assert(await playback.isDisabled());
    finish();
    await dialog.getByText("播放设置未保存",{exact:true}).waitFor();
  } finally {
    finish();
    await page.unroute("**/api/action",rejectSetting);
  }
  assert.equal(await playback.isChecked(),previous);
  assert(await playback.isEnabled());
  await btn("关闭").click();

  await page.reload();
  for(const f of [current,big])await page.locator('input[aria-label="选择 '+f.name+'"]').check();
  await btn("更多",page.locator(".toolbar")).click();
  await btn("导出文件",page.locator("dialog[open]")).click();
  await dialog.locator("select").first().selectOption("all");
  await dialog.getByText(/预计 3 份文件/).waitFor();
  await dialog.locator(".portable-split summary").click();
  await dialog.locator("select").last().selectOption("1");
  await btn("生成导出包").click();
  const parts=dialog.locator(".portable-list a");
  await parts.nth(1).waitFor();
  await requestDownload(parts.first());
  await parts.first().getByText("已请求").waitFor();
  await dialog.getByText(/已请求 1 \/ 2 卷/).waitFor();
  assert.equal(await parts.nth(1).getByText("已请求").count(),0);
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
  const oldPart=url+await parts.first().getAttribute("href");
  const released=page.waitForResponse(response=>response.url()===url+"/api/portable/release");
  await btn("调整导出选项").click();
  assert((await released).ok());
  assert.equal((await api.get(oldPart)).status(),409);
  assert.equal(await dialog.locator("select").first().inputValue(),"all");
  await btn("生成导出包").click();
  await parts.nth(1).waitFor();
  await btn("释放并关闭").click();
  for(const f of [current,big])await page.locator('input[aria-label="选择 '+f.name+'"]').uncheck();
  await btn("导入方式",page).click();
  await btn("导入导出包",page.locator("dialog[open]")).click();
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
  await dialog.getByPlaceholder("筛选导入路径").fill(big.name);
  await btn("跳过冲突").click();
  assert(await btn("确认导入").isDisabled(),"筛选外的同名文件仍需处理");
  await btn("重置名称和勾选").click();
  assert.equal(await dialog.locator(".portable-line.conflict").count(),2);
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
  console.log("浏览器验证通过：预览失败重试、播放设置回退、原件和分卷下载反馈、授权、版本范围、清单、损坏阻断及冲突导入");
};
