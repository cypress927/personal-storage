const assert = require("node:assert/strict");

// Reuse the file already uploaded to the isolated UI instance. Page zoom
// changes the CSS viewport. Changing deviceScaleFactor alone would miss this.
module.exports = async function ({page, btn, dialog, file}) {
  const original = page.viewportSize(), location = page.url();
  const resize = (width,height) => page.setViewportSize({width,height});
  const main = page.locator("main.main");
  const header = dialog.locator("h2").first();
  const rows = page.locator(".scroll");
  const toolbar = page.locator(".toolbar");
  const frames = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(()=>requestAnimationFrame(resolve))));

  // A bounding box inside the viewport may still be under a sticky header,
  // another panel, or a clipping ancestor. Check the real pointer target.
  async function reachable(target, label, scroll = true) {
    if (scroll) await target.evaluate(el=>el.scrollIntoView({block:"center",inline:"nearest"}));
    await frames();
    const hit = await target.evaluate(el=>{
      const b=el.getBoundingClientRect(), x=b.left+b.width/2, y=b.top+b.height/2;
      const at=document.elementFromPoint(x,y);
      if (at && el.contains(at) && b.height>0 && b.width>0) return true;
      return [innerWidth,innerHeight,el.className,b.x,b.y,b.width,b.height,at?.outerHTML?.slice(0,100)];
    });
    assert.equal(hit,true,label+" "+JSON.stringify(hit));
  }

  // Use wheel input as well as scrollIntoView. JavaScript can still move
  // overflow:hidden containers that a user cannot scroll.
  async function wheelEnd(container,down=true) {
    const box=await container.boundingBox();
    await page.mouse.move(box.x+10,box.y+box.height/2);
    await page.mouse.wheel(0,down?3000:-3000);
    await page.waitForFunction(({selector,down})=>{
      const el=document.querySelector(selector);
      return down ? el.scrollHeight-el.clientHeight-el.scrollTop<2 : el.scrollTop<2;
    },{selector:container===main?"main.main":"dialog[open]",down});
  }

  async function checkDialog(last) {
    await header.waitFor();
    await frames();
    const state=await dialog.evaluate(el=>{
      const b=el.getBoundingClientRect();
      return [el.scrollTop<2,b.y>=-1,b.bottom<=innerHeight+1,b.x>=-1,b.right<=innerWidth+1,
        el.scrollWidth<=el.clientWidth+1,el.scrollHeight>el.clientHeight];
    });
    assert.deepEqual(state,[true,true,true,true,true,true,true],await header.innerText());
    await reachable(header,"标题",false);
    await wheelEnd(dialog);
    await reachable(last,"末项",false);
    await wheelEnd(dialog,false);
    await reachable(header,"返回顶部",false);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
  }

  await page.locator(".topbar input").fill(file.name);
  await page.locator(".results .filename").first().click();
  const lastRow=page.locator(".results [data-node]").last();
  for(const [width,height] of [[1280,720],[1024,576],[960,541],[960,540],[853,480],[783,322],
                                [761,360],[760,360],[640,300],[512,288],[320,240]]) {
    await resize(width,height);
    assert(await rows.evaluate(el=>el.clientHeight>=120),"列表被压缩 "+width+"×"+height);
    assert(await main.evaluate(el=>el.scrollWidth<=el.clientWidth+1),"页面横向溢出 "+width);
    await reachable(btn("更多",toolbar),"工具栏");
    await reachable(lastRow,"搜索结果");
    await reachable(btn("查看记录",main),"底部记录");
  }
  await resize(640,300);
  await wheelEnd(main,false);
  await wheelEnd(main);
  await reachable(btn("查看记录",main),"滚动到底部",false);
  await wheelEnd(main,false);
  await reachable(btn("退出搜索"),"返回搜索栏",false);

  // Keep a dialog open during a resize, then exercise the nested body and
  // the footer independently without triggering an export or a deletion.
  await resize(1280,720);
  await btn("预览",page.locator(".details")).click();
  await dialog.locator(".portable-text").waitFor();
  await resize(640,220);
  await checkDialog(dialog.getByRole("link",{name:"下载原件"}));
  await resize(783,322);
  await btn("更多",toolbar).click();
  await btn("导出文件",dialog).click();
  await checkDialog(btn("生成导出包",dialog));
  await btn("分享链接",toolbar).click();
  await checkDialog(btn("创建分享链接",dialog));
  await btn("更多",toolbar).click();
  await checkDialog(btn("移入回收站",dialog));
  await btn("退出搜索").click();
  await resize(320,240);
  await btn("高级搜索").click();
  await checkDialog(btn("应用筛选",dialog));
  await btn("导入方式").click();
  await btn("增量导入与照片归档",dialog).click();
  await checkDialog(btn("关闭",dialog).last());

  await btn(file.name+" 更多").click();
  await btn("查看详情",dialog).click();
  await reachable(btn("移入回收站",page.locator(".details")),"详情末项");
  await btn("关闭详情").click();
  await btn("账号菜单").click();
  await btn("管理员",dialog).click();
  const tabs=page.locator(".admin-tabs").first();
  await btn("维护计划",tabs).click();
  await resize(800,500);
  await page.evaluate(()=>document.documentElement.style.fontSize="20px");
  assert(await tabs.evaluate(el=>el.scrollWidth<=el.clientWidth+1),"放大文字后管理员页签应换行");
  await reachable(btn("管理记录",tabs),"管理员末项");
  await page.evaluate(()=>document.documentElement.style.removeProperty("font-size"));
  await resize(1024,450);
  await btn("设置计划备份").click();
  await checkDialog(btn("保存计划",dialog));
  await resize(640,300);
  await btn("账号与配额",tabs).click();
  await btn("添加账号").click();
  await checkDialog(btn("添加账号",dialog));
  await resize(850,400);
  await btn("个人设置",page.locator(".sidebar")).click();
  await btn("账号与数据",page.locator(".section-nav")).click();
  await reachable(page.locator('a[href="/licenses"]'),"设置末项");
  await btn("任务与记录",page.locator(".sidebar")).click();
  await reachable(page.locator(".heading h1"),"新页面标题",false);
  await page.setViewportSize(original);
  await page.goto(location);
  await page.reload();
  await page.locator(".filename",{hasText:file.name}).first().waitFor();
  console.log("浏览器验证通过：缩放、矮窗口、列表、文件详情、弹窗首尾滚动、管理员和切页定位");
};
