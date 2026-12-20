const { spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");

const mode = process.argv[2];
if (process.argv.length > 3 || ![undefined, "--layout-only", "--skip-layout"].includes(mode)) {
  throw new Error("用法：node tests/ui.cjs [--layout-only | --skip-layout]");
}
const layoutOnly = mode === "--layout-only";
const { chromium } = require(process.env.CLOUD_DRIVE_PLAYWRIGHT || "playwright");
const {work,createInstance,closeInstance} = require("./ui_cleanup.cjs");
const root = createInstance(layoutOnly ? "layout-" : "ui-");
const program=process.platform==="win32"?"cloud-drive.exe":"cloud-drive";
const exe = path.join(root, program);
fs.copyFileSync(path.join(work,"target",process.env.PROFILE||"debug",program),exe);
const server = spawn(exe, ["--port","0"],{cwd:root,stdio:["ignore","pipe","inherit"]});
let browser, page;
const errors=[];
const shot = async (name,source=page)=>{
  if(name!=="error"&&process.env.UI_SCREENSHOTS!=="1")return;
  const file=path.join(work,"screenshots",(layoutOnly ? "layout-" : "")+name+".png");
  await source.screenshot({path:file,animations:'disabled'});
  if(name==="error")console.error("失败截图",file);
};
(async()=>{
  const [line]=await once(server.stdout,"data");
  const url=line.toString().match(/http:\/\/127\.0\.0\.1:\d+/)[0];
  browser=await chromium.launch({headless:true,downloadsPath:root});
  page=await browser.newPage({viewport:{width:1440,height:900}});
  page.setDefaultTimeout(6000);
  page.on("pageerror",e=>{console.log(e.message);errors.push(e.message)});
  page.on("console",m=>{if(m.type()==="warning")console.log(m.text().slice(0,250))});
  const btn=(name,outer=page)=>outer.getByRole("button",{name,exact:true});
  // Pending tasks and expiring shares append a count to the accessible name.
  // Anchor both ends so 空间 never matches 媒体空间.
  const nav=name=>page.locator(".sidebar nav").getByRole("button",{
    name:new RegExp("^"+name+"(?:\\s*\\d+)?$")
  }).click();
  const dialog=page.locator("dialog[open]").first();
  const file={name:"春季画册.txt",mimeType:"text/plain",buffer:Buffer.from("My drive")};
  await page.goto(url);
  await page.locator('input[autocomplete=username]').fill("林然");
  await page.locator('input[type=password]').fill(randomUUID());
  const createOwner = async () => {
    await btn("创建管理员账号").click();
    await btn("新建文件夹").waitFor();
  };
  if (layoutOnly) {
    // Match the nested breadcrumb without running the feedback scenarios.
    await createOwner();
    await btn("新建文件夹").click();
    await dialog.locator("input").fill("设计资料");
    await dialog.locator('button[type="submit"]').click();
    await dialog.waitFor({state:"hidden"});
  } else {
    await shot("setup");
    // Commit setup and set the cookie, then corrupt the response body.
    // The client must reconcile the session instead of creating a second one.
    let setupCalls=0;
    const lostSetup=async route=>{
      if(route.request().postDataJSON().action!=="setup")return route.continue();
      setupCalls++;
      const response=await route.fetch();
      await route.fulfill({response,body:"{"});
    };
    await page.route("**/api/action",lostSetup);
    try {
      await createOwner();
      assert.equal(setupCalls,1);
    } finally { await page.unroute("**/api/action",lostSetup); }
    await require("./feedback.cjs")({page,btn,dialog,nav,shot});
  }
  await page.locator("tbody tr").first().dblclick();
  await page.locator("h1",{hasText:"设计资料"}).waitFor();
  const upload=async()=>{
    const chooser=page.waitForEvent("filechooser");
    await btn("上传").click();
    await (await chooser).setFiles(file);
  };
  await upload();
  await page.locator(".filename",{hasText:file.name}).click();
  await page.locator(".details h3",{hasText:file.name}).waitFor();
  if (!layoutOnly) await shot("drive");
  if (mode !== "--skip-layout") await require("./layout.cjs")({page,btn,dialog,file});
  if (layoutOnly) {
    assert.deepEqual(errors,[]);
    return;
  }
  await upload();
  await page.locator(".feedback.error").waitFor();
  await page.reload();
  await nav("任务与记录");
  await btn("处理保存").click();
  await shot("conflict");
  await btn("重试保存").click();
  await dialog.waitFor({state:"hidden"});
  await nav("空间");
  await page.locator("text=已用 16 B").first().waitFor();
  await nav("我的文件");
  await page.locator("tbody tr").first().dblclick();
  await page.locator("tbody tr").nth(1).waitFor();
  await page.locator("tbody tr").first().click();
  await btn("移入回收站",page.locator(".toolbar")).click();
  await btn("移入回收站",dialog).click();
  await nav("回收站");
  await page.locator("tbody tr").first().click();
  // A failed estimate cannot authorize deletion. Keep the same selection
  // and repeat the estimate in the current dialog without committing.
  await page.route("**/api/action",route=>route.fulfill({
    status:409,json:{error:"暂时无法估算空间"}
  }),{times:1});
  await btn("彻底删除",page.locator(".toolbar")).click();
  await dialog.locator('[role="alert"]:focus').waitFor();
  assert(await btn("彻底删除",dialog).isDisabled());
  await btn("重新核对空间",dialog).click();
  await dialog.getByText("个人配额将释放").waitFor();
  assert(await btn("彻底删除",dialog).isEnabled());
  await btn("取消",dialog).click();
  await btn("恢复",page.locator(".toolbar")).click();
  await btn("恢复",dialog).click();
  await nav("我的文件");
  await page.locator("tbody tr").first().dblclick();
  await btn(file.name+" 更多").click();
  await btn("重命名",dialog).click();
  await dialog.locator("input").fill("第一次计划.txt");
  await btn("加入待处理",dialog).click();
  await nav("任务与记录");
  await btn("文件任务",page.locator(".section-nav")).click();
  await btn("继续处理").click();
  await dialog.locator("input").fill("更新画册.txt");
  await btn("更新计划",dialog).click();
  await dialog.waitFor({state:"hidden"});
  await page.reload();
  await btn("继续处理").click();
  assert.equal(await dialog.locator("input").inputValue(),"更新画册.txt");
  await btn("重命名",dialog).click();
  await dialog.waitFor({state:"hidden"});
  assert.equal(await btn("继续处理").count(),0);

  // A resumed task must reject a wrong file even on a second click.
  const headers={"X-Drive":"1"};
  const resume={...file,name:"断点测试.txt"};
  const task=await (await page.request.post(url+"/api/action",{
    headers,data:{key:randomUUID(),action:"createUpload",parent:0,name:resume.name,size:file.buffer.length}
  })).json();
  assert.equal(task.status,"uploading");
  const partial=await page.request.post(url+"/api/part?id="+task.id+"&offset=0",{
    headers,data:file.buffer.subarray(0,3)
  });
  assert.equal(partial.status(),200);
  await page.reload();
  await btn("上传空间",page.locator(".section-nav")).click();
  const choose=async value=>{
    const chooser=page.waitForEvent("filechooser");
    await btn("继续上传").click();
    await (await chooser).setFiles(value);
  };
  await choose({...resume,buffer:Buffer.alloc(file.buffer.length)});
  await page.locator(".task-row .notice",{hasText:"不一致"}).waitFor();
  await choose(resume);
  await page.locator(".record",{hasText:"已保存 · "+resume.name}).waitFor();
  const snapshot=await (await page.request.get(url+"/api/state")).json();
  const node=snapshot.nodes.find(n=>n.name===resume.name);
  assert.deepEqual(await (await page.request.get(url+"/api/download?version="+node.current)).body(),file.buffer);
  assert(snapshot.nodes.some(n=>n.name==="更新画册.txt"));
  console.log("浏览器验证通过：计划跨刷新继续、续传拒绝错误文件、重选正确文件后保存");
  await btn("操作记录").click();
  await btn("撤销重命名 · 更新画册.txt").click();
  assert.equal(await dialog.locator("input").inputValue(),file.name);
  await btn("重命名",dialog).click();
  await dialog.waitFor({state:"hidden"});
  await btn("撤销重命名 · "+file.name).waitFor();
  await page.locator("input[type=search]").fill("去重");
  await page.locator(".settings-matches button",{hasText:"新写入去重"}).click();
  await page.locator(".admin-setting",{hasText:"新写入去重"}).waitFor();
  await require("./admin_feedback.cjs")(page);
  await btn("存储维护",page.locator(".admin-tabs").first()).click();
  await btn("校验文件内容").click();
  await btn("校验文件内容",dialog).click();
  await page.locator(".admin-heading",{hasText:"全部一致"}).waitFor();
  console.log("浏览器验证通过：撤销重命名、同名搜索设置、校验文件内容");
  await nav("我的文件");
  await page.locator(".profile").click();
  await btn("管理员",dialog).click();
  await page.locator(".admin-tabs").first().waitFor();
  await shot("admin");
  await btn("备份与迁移",page.locator(".admin-tabs").first()).click();
  const backups=async()=> (await (await page.request.get(url+"/api/state")).json()).admin.backups;
  const beforeBackup=(await backups()).length;
  await btn("创建备份").click();
  await require("./retry.cjs")(page, "backup", dialog, btn("创建备份",dialog),
    ()=>dialog.waitFor({state:"hidden"}));
  assert.equal((await backups()).length,beforeBackup+1);
  await require("./admin_feedback.cjs").backup(page);
  await btn("迁移").click();
  await shot("migration");
  await nav("我的文件");
  await page.setViewportSize({width:390,height:844});
  await page.locator("tbody tr",{hasText:"设计资料"}).click();
  await page.locator("tbody tr").nth(1).waitFor();
  await shot("mobile");
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
  await page.setViewportSize({width:1440,height:900});
  await require("./background_ui.cjs")({page,url});
  await require("./highlights.cjs")({page,url});
  await require("./search.cjs")({page,btn,nav,shot,dialog,url});
  await require("./collections_ui.cjs")({page,btn,nav,dialog,url});
  await require("./portable.cjs")({page,url});
  await require("./library_ui.cjs")({page,btn,nav,dialog,url,shot});
  await require("./photos_ui.cjs")({page,btn,nav,dialog,url,shot});
  await require("./space_ui.cjs")({page,btn,nav,dialog,url,shot});
  await require("./live_playback.cjs")({page,btn,nav,dialog});
  await require("./journeys.cjs")({page,url,shot});
  await require("./remote_ui.cjs")({page,url,shot,root});
  await require("./docs_ui.cjs")(browser);
  assert.deepEqual(errors,[]);
  console.log("浏览器验证通过：首次启动、目录、上传、重名重试、空间、回收恢复、管理员和手机布局");
})().catch(async e=>{
  console.error(e);process.exitCode=1;
  if(page){console.error((await page.locator("body").innerText()).slice(-750));await shot("error")}
}).finally(()=>closeInstance(root,browser,server,"SIGINT"));
