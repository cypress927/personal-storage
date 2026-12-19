const assert=require("node:assert/strict");
const {randomUUID}=require("node:crypto");

// Starts with the explicit cross-space copy created by photos_ui.cjs.
module.exports=async({page,btn,nav,dialog,url})=>{
  const name="天际-样片乙.png", first="天际-样片甲.png";
  const state=async()=>await (await page.request.get(url+"/api/state")).json();
  const search=page.locator(".topbar input[type=search]");
  const scope=page.locator(".scope"), toolbar=page.locator(".toolbar");
  const result=page.locator(".results tbody tr");
  const paired=(await state()).nodes.filter(n=>n.name===name);
  assert.equal(paired.length,2);
  const photo=paired.find(f=>f.photo),file=paired.find(f=>!f.photo);
  const row=id=>page.locator('tr[data-node="'+id+'"]');
  const submit=async label=>{
    await btn(label,dialog).click();
    await dialog.waitFor({state:"hidden"});
  };
  // A new archive directory must not inherit matching names from Photos.
  // One image matches its namesake byte for byte, the other only by name.
  const original=await page.request.get(url+"/api/download?version="+photo.current);
  assert(original.ok());
  const buffer=await original.body();
  await btn("导入方式").click();
  await btn("增量导入与照片归档",dialog).click();
  const picker=page.waitForEvent("filechooser");
  await btn("选择照片",dialog).click();
  await (await picker).setFiles([first,name].map(name=>({name,mimeType:"image/png",buffer})));
  const months=dialog.getByLabel("指定归档月份");
  for(const i of [0,1])await months.nth(i).fill("2025-05");
  await btn("开始上传 2 项",dialog).waitFor();
  assert.equal(await dialog.locator(".lib-row",{hasText:"内容重复"}).count(),2);
  assert.equal(await dialog.getByLabel(/作为原文件的新版本/).count(),0);
  await btn("关闭",dialog).last().click();

  await search.fill(name);
  await result.nth(1).waitFor();
  assert.equal(await result.locator("mark").count(),2);
  // Viewing a photo must not navigate away from the search, expand the
  // slideshow to unrelated photos or discard a mixed selection.
  await page.getByLabel("全选",{exact:true}).check();
  await row(photo.id).press("Enter");
  await dialog.getByRole("img",{name,exact:true}).waitFor();
  assert(await btn("下一项",dialog).isDisabled());
  await submit("关闭");
  assert.equal(await result.count(),2);
  assert(await page.getByLabel("全选",{exact:true}).isChecked());
  assert(await row(photo.id).evaluate(el=>el===document.activeElement));
  await page.getByLabel("全选",{exact:true}).uncheck();
  await scope.getByLabel("所属空间").selectOption("photos");
  await row(photo.id).waitFor();
  assert.equal(await result.count(),1);
  await btn("打开所在位置 "+name).click();
  await page.locator('.ph-photo[data-node="'+photo.id+'"]:focus').waitFor();
  await page.goBack();
  await row(photo.id).waitFor();
  assert.equal(await scope.getByLabel("所属空间").inputValue(),"photos");
  await btn("退出搜索").click();

  await nav("媒体空间");
  await search.fill("西湖");
  await result.locator(".excerpt mark",{hasText:"西湖"}).first().waitFor();
  assert.equal(await scope.getByLabel("所属空间").inputValue(),"photos");
  await btn("高级搜索").click();
  await dialog.getByLabel("筛选字段").selectOption("space");
  await dialog.getByLabel("所属空间").selectOption("photos");
  await btn("添加条件",dialog).click();
  await dialog.getByLabel("筛选字段").last().selectOption("taken");
  await dialog.getByLabel("拍摄日期").fill("2024-03-01");
  await submit("应用筛选");
  await result.filter({hasText:first}).waitFor();
  await btn("保存智能相册").click();
  await dialog.locator("input").fill("杭州之行");
  await submit("保存智能相册");
  await btn("退出搜索").click();
  await btn("相册").click();
  await btn("智能相册").click();
  await btn("杭州之行").click();
  await result.filter({hasText:first}).waitFor();
  await nav("我的文件");
  await search.fill(name);
  await result.nth(1).waitFor();
  await page.getByLabel("全选",{exact:true}).check();
  assert.equal(await btn("移动",toolbar).count(),0);
  await btn("移入回收站",toolbar).click();
  await submit("移入回收站");
  await nav("媒体空间");
  await btn("媒体空间回收站").click();
  await row(photo.id).waitFor();
  assert.equal(await row(file.id).count(),0);
  await search.fill(name);
  await result.filter({hasText:name}).waitFor();
  assert.equal(await scope.getByLabel("数据状态").inputValue(),"trash");
  assert.equal(await btn("清空媒体空间回收站").count(),0);
  await btn("退出搜索").click();
  await btn("清空媒体空间回收站").click();
  assert.equal(await dialog.locator(".chosen li").count(),1);
  const late=(await state()).nodes.find(n=>n.name===first);
  const change=await page.request.post(url+"/api/action",{headers:{"X-Drive":"1"},
    data:{action:"trash",id:late.id,rev:late.rev,key:randomUUID()}});
  assert(change.ok());
  await page.setViewportSize({width:320,height:240});
  await submit("清空媒体空间回收站");
  await row(late.id).waitFor();
  const nodes=(await state()).nodes;
  assert(!nodes.some(n=>n.id===photo.id));
  assert(nodes.some(n=>n.id===file.id&&n.trash===n.id));
  await scope.getByLabel("回收站范围").selectOption("all");
  await row(file.id).waitFor();
  await page.setViewportSize({width:1440,height:900});
  for(const n of [late,file])await row(n.id).getByRole("checkbox").check();
  await btn("恢复",toolbar).click();
  await submit("恢复");
  const restored=(await state()).nodes;
  for(const n of [late,file])assert(restored.some(item=>item.id===n.id&&!item.trash&&item.parent===n.parent));
  await nav("我的文件");
  console.log("浏览器验证通过，照片定位、搜索高亮、保存智能相册、按空间清空、快照之外的新回收项保护、跨空间恢复");
};
