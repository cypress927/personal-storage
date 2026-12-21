const assert=require("node:assert/strict");
const {randomUUID}=require("node:crypto");
module.exports=async ({page,btn,nav,dialog,url,shot})=>{
  await page.goto(url);
  await page.reload();
  const send=async(action,fields)=>{
    const res=await page.request.post(url+"/api/action",{headers:{"X-Drive":"1"},data:{action,key:randomUUID(),...fields}});
    assert.equal(res.status(),200);return res.json()
  };
  const state=async()=> (await page.request.get(url+"/api/state")).json();
  const choose=async(button,data)=>{
    const chooser=page.waitForEvent("filechooser");
    await button.click();await (await chooser).setFiles(data)
  };
  const pickFile=(name,buffer="same-text")=>({name,mimeType:"text/plain",buffer:Buffer.from(buffer)});
  const folder=(await send("mkdir",{name:"整理测试",parent:0})).id;
  await page.goto(url+"/#files/"+folder);await page.reload();
  assert.equal(await page.locator(".topbar input[type=search]").getAttribute("placeholder"),"在全部空间中搜索");
  // File picker responses can arrive after a navigation or a refresh that
  // removed the current folder. Never send those bytes to the root instead.
  const choosing=page.waitForEvent("filechooser");
  await btn("上传").click();
  const late=await choosing;
  await nav("我的文件");
  await late.setFiles(pickFile("不应落入根目录.txt"));
  await page.locator(".feedback.error").getByText(/原文件夹已变化/).waitFor();
  assert(!(await state()).uploads.some(t=>t.name==="不应落入根目录.txt"));
  await page.goto(url+"/#files/"+folder);await page.reload();
  await btn("添加常用位置").click();
  await btn("移出常用位置").waitFor();
  const pair=[pickFile("files-a.txt"),pickFile("files-b.txt")];
  await choose(btn("上传"),pair);
  await btn("开始上传 2 项",dialog).click();
  await page.locator(".filename",{hasText:pair[1].name}).waitFor();
  // Both clicks of a desktop double-click must land on the same item.
  await page.locator('button[title="网格"]').click();
  const tile = page.locator(".tile",{hasText:pair[1].name});
  await tile.waitFor();
  const initialSize = page.viewportSize();
  for(const width of [1440,1024,800]){
    await page.setViewportSize({width,height:740});
    const before=await tile.boundingBox();
    await tile.click();
    await page.locator(".details h3",{hasText:pair[1].name}).waitFor();
    assert.deepEqual(await tile.boundingBox(),before,"打开详情时移动了网格项目 "+width);
    await btn("关闭详情").click();
  }
  await tile.dblclick();
  await dialog.locator("pre").waitFor();
  await btn("关闭",dialog).click();
  await btn("关闭详情").click();
  await page.setViewportSize(initialSize);
  await page.locator('button[title="列表"]').click();
  await page.locator(".filename",{hasText:pair[1].name}).waitFor();
  await choose(btn("上传"),pair);
  await dialog.getByText("没有新增或变化的文件。").waitFor();
  await btn("关闭",dialog).last().click();
  await page.getByLabel("全选",{exact:true}).check();
  await btn("更多",page.locator(".toolbar")).click();
  await btn("批量重命名",dialog).click();
  await dialog.getByLabel("前缀").fill("冬天-");
  await shot("batch");
  await btn("确认重命名 2 项").click();
  await dialog.waitFor({state:"hidden"});
  await page.locator(".filename",{hasText:"冬天-files-b.txt"}).waitFor();
  await nav("任务与记录");
  await btn("操作记录",page.locator(".section-nav")).click();
  await btn("撤销批量重命名").first().click();
  await btn("确认重命名 2 项").click();
  await dialog.waitFor({state:"hidden"});
  assert.equal((await state()).nodes.filter(f=>f.parent===folder&&f.name.startsWith("files-")).length,2);
  await page.locator("input[type=search]").fill("files-");
  await page.getByLabel("搜索范围").selectOption(String(folder));
  await page.locator(".results tbody tr").nth(1).waitFor();
  await btn("保存视图").click();
  await dialog.locator("input").fill("我的冬天");
  await btn("保存视图",dialog).click();await dialog.waitFor({state:"hidden"});
  await nav("整理与查找");
  await shot("library");
  await btn("我的冬天").click();
  await page.locator(".results tbody tr").nth(1).waitFor();
  assert.equal(await page.getByLabel("搜索范围").inputValue(),String(folder));
  const query=page.locator(".topbar input[type=search]");
  await query.fill("");
  assert.equal(await page.getByLabel("搜索范围").inputValue(),String(folder));
  assert.match(await query.getAttribute("placeholder"),/整理测试.*及子目录/);
  await btn("退出搜索").click();
  await btn("高级搜索").click();
  await dialog.getByLabel("筛选字段").selectOption("path");
  await dialog.getByLabel("关键词").fill("整理测试");
  await btn("添加条件",dialog).click();
  await dialog.getByLabel("筛选字段").last().selectOption("shared");
  await dialog.getByLabel("分享状态").selectOption("false");
  await btn("应用筛选",dialog).click();
  await page.locator(".results tbody tr").nth(1).waitFor();
  assert.equal(await page.locator(".results tbody tr").count(),2);
  await btn("退出搜索").click();
  await btn("导入方式").click();
  await btn("增量导入与照片归档",dialog).click();
  await choose(btn("增量导入文件",dialog),[pickFile("files-a.txt","updated"),pair[1]]);
  await dialog.getByText(/内容有变化/).waitFor();
  await dialog.getByLabel(/作为原文件的新版本/).check();
  await btn("开始上传 1 项",dialog).click();
  await dialog.waitFor({state:"hidden"});
  await page.waitForFunction(async id=>(await (await fetch("/api/state")).json()).nodes.some(f=>f.parent===id&&f.history>0),folder);
  await btn("导入方式").click();
  await btn("增量导入与照片归档",dialog).click();
  const noDate={name:"without-date.png",mimeType:"image/png",buffer:Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO++rXcAAAAASUVORK5CYII=","base64")};
  const app1=Buffer.alloc(76);
  app1.writeUInt16BE(0xffd8);app1.writeUInt16BE(0xffe1,2);app1.writeUInt16BE(72,4);
  app1.write("Exif",6);app1.write("II",12);app1.writeUInt16LE(42,14);app1.writeUInt32LE(8,16);
  app1.writeUInt16LE(1,20);app1.writeUInt16LE(0x8769,22);app1.writeUInt32LE(26,30);
  app1.writeUInt16LE(1,38);app1.writeUInt16LE(0x9003,40);app1.writeUInt32LE(44,48);
  app1.write("2021:07:19",56);
  await choose(btn("选择照片"),[noDate,{name:"exif.jpg",mimeType:"image/jpeg",buffer:app1}]);
  await dialog.getByText("2021/07/exif.jpg",{exact:false}).waitFor();
  await dialog.getByLabel("指定归档月份").fill("2022-04");
  await dialog.getByText("2022/04/without-date.png",{exact:false}).waitFor();
  await shot("import");
  await btn("关闭",dialog).last().click();

  // An automatic refresh while a dialog is open must not silently approve
  // the new target revision. Reopening is an explicit fresh confirmation.
  const child="目录确认测试";
  const startFolder=async()=>{
    await btn("新建文件夹").click();
    await dialog.locator("input").fill(child);
  };
  await startFolder();
  await send("mkdir",{name:"其他窗口新增",parent:folder});
  await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.locator(".filename",{hasText:"其他窗口新增"}).waitFor();
  await btn("新建文件夹",dialog).click();
  await dialog.getByRole("alert").filter({hasText:"目标文件夹已变化"}).waitFor();
  assert(!(await state()).nodes.some(n=>n.name===child));
  await btn("取消",dialog).click();
  await startFolder();
  await btn("新建文件夹",dialog).click();
  await page.locator(".filename",{hasText:child}).waitFor();

  // Favorites can show a directory and its descendants in the same list.
  const favorite=async name=>{
    await btn(name+" 更多").click();
    await btn("收藏",dialog).click();
    await page.locator(".feedback",{hasText:"已收藏"}).getByText(name,{exact:true}).waitFor();
  };
  await favorite(pair[0].name);
  assert(await page.getByLabel("选择 "+pair[0].name,{exact:true}).isChecked());
  await nav("我的文件");
  await favorite("整理测试");
  await nav("收藏");
  await page.getByLabel("选择 "+pair[0].name,{exact:true}).check();
  await page.getByLabel("选择 整理测试",{exact:true}).check();
  await btn("移入回收站",page.locator(".toolbar")).click();
  assert.deepEqual(await dialog.locator(".chosen li").allTextContents(),["整理测试"]);
  await btn("取消",dialog).click();
  await btn(pair[0].name+" 更多").click();
  await btn("取消收藏",dialog).click();
  await page.locator(".feedback",{hasText:"已取消收藏"}).waitFor();
  assert.equal(await page.locator(".toolbar .selection").count(),0);
  assert.equal(await page.getByLabel("全选",{exact:true}).isChecked(),false);

  await nav("空间");
  await btn("自动清理规则",page.locator(".section-nav")).click();
  await btn("设置规则").click();await dialog.locator("input[type=checkbox]").first().check();
  await dialog.getByLabel(/我已核对清单/).check();
  await btn("保存规则").click();await dialog.waitFor({state:"hidden"});
  assert.equal((await state()).rule.enabled,true);
  await btn("设置规则").click();await dialog.locator("input[type=checkbox]").first().uncheck();
  await btn("保存规则").click();await dialog.waitFor({state:"hidden"});
  assert.equal((await state()).rule.enabled,false);
  await shot("space");
  // A second tab wrote a foreign prefix while this tab kept a local File.
  // Do not append the rest of our file to a prefix we have never checked.
  await nav("我的文件");
  const race=pickFile("断点并发.txt","original");
  await page.route("**/api/part?*",async route=>{
    const prefix=await page.request.post(route.request().url(),{
      headers:{"X-Drive":"1"},data:Buffer.from("new")
    });
    assert(prefix.ok());
    await route.fulfill({status:400,json:{error:"模拟另一窗口抢先写入"}});
  },{times:1});
  await choose(btn("上传"),race);
  await page.locator(".feedback.error",{hasText:"模拟另一窗口"}).waitFor();
  await nav("任务与记录");
  const raceRow=page.locator(".task-row",{hasText:race.name});
  await btn("继续上传",raceRow).click();
  await raceRow.locator(".notice",{hasText:"不一致"}).waitFor();
  assert.equal((await state()).uploads.find(t=>t.name===race.name).received,3);
  await choose(btn("继续上传",raceRow),pickFile(race.name,"new-data"));
  await page.locator(".record",{hasText:"已保存 · "+race.name}).waitFor();
  const saved=(await state()).nodes.find(n=>n.name===race.name);
  assert.equal(await (await page.request.get(url+"/api/download?version="+saved.current)).text(),"new-data");
  await nav("个人设置");
  await btn("上传与提醒",page.locator(".section-nav")).click();
  await page.getByLabel("上传限速（KiB/s）").fill("256");
  await btn("保存限速").click();
  await page.waitForFunction(async()=> (await (await fetch("/api/state")).json()).user.prefs.uploadLimit===256);
  await nav("我的文件");
  const queue=[pickFile("large-buffer.bin",Buffer.alloc(700*1024,123)),pickFile("next-file.bin"),pickFile("last-file.bin")];
  await choose(btn("上传"),queue);
  await btn("开始上传 3 项",dialog).click();
  await nav("任务与记录");
  await btn("暂停排队").click();
  await page.locator(".lib-row",{hasText:"last-file.bin"}).getByText("移至队首").click();
  await page.locator(".lib-row",{hasText:"next-file.bin"}).getByText("移出排队").click();
  await btn("继续排队").click();
  await page.locator(".record",{hasText:"已保存 · last-file.bin"}).waitFor({timeout:16000});
  assert(!(await state()).nodes.some(f=>f.name==="next-file.bin"));
  await btn("操作记录",page.locator(".section-nav")).click();
  const download=page.waitForEvent('download');await btn("导出任务明细").click();
  const receipt=await download;const content=JSON.parse(require("node:fs").readFileSync(await receipt.path(),"utf8"));
  assert(content.uploads.some(t=>t.name==="last-file.bin"&&t.status==="saved"));
  assert(!JSON.stringify(content).includes("password"));
  await nav("我的文件");
  const images=await page.evaluate(()=>{
    const c=document.createElement("canvas");c.width=100;c.height=100;
    return ["#385782","#395780"].map(color=>{const ctx=c.getContext("2d");ctx.fillStyle=color;ctx.fillRect(0,0,100,100);
      ctx.fillStyle="white";ctx.fillRect(12,12,40,40);return c.toDataURL().split(",")[1]})
  });
  await choose(btn("上传"),images.map((img,i)=>({name:"sim-"+i+".png",mimeType:"image/png",buffer:Buffer.from(img,"base64")})));
  await btn("开始上传 2 项").click();
  await page.locator(".filename",{hasText:"sim-1.png"}).waitFor();
  await nav("整理与查找");
  await btn("相似图片",page.locator(".section-nav")).click();
  await btn("分析相似图片").click();
  await page.locator(".lib-row",{hasText:"sim-1.png"}).waitFor();
  await nav("我的文件");await nav("整理与查找");
  await btn("相似图片",page.locator(".section-nav")).click();
  await page.locator(".lib-row",{hasText:"sim-1.png"}).waitFor();
  await btn("清除分组").click();
  await page.locator(".lib-row",{hasText:"sim-1.png"}).waitFor({state:"detached"});
  assert.equal(await page.locator(".lib-row",{hasText:"sim-1.png"}).count(),0);
  await nav("任务与记录");
  await btn("文件任务",page.locator(".section-nav")).click();
  await btn("维护计划").click();
  await btn("设置定期巡检").waitFor();
  await shot("ops");
  await btn("系统设置",page.locator(".admin-tabs").first()).click();
  await page.getByText("仅本机",{exact:true}).waitFor();
  await page.setViewportSize({width:360,height:780});
  for(const path of ["library","tasks","space","settings","files"]){
    await page.goto(url+"/#"+path+"/0");await page.reload();
    await page.locator(".main h1").waitFor();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth===innerWidth),path);
    await shot("mobile-"+path)
  }
  await page.setViewportSize({width:1440,height:900});
  console.log("浏览器验证通过：增量比对、批量改名与撤销、常用位置、范围和保存视图、路径和分享、照片归档、回收规则及移动布局");
};
