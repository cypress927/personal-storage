const assert = require("node:assert/strict");

// Hold the response until the actual UI has been observed. No timer is
// needed to make a fast development machine look like a slow connection.
module.exports = async function ({page, btn, dialog, nav, shot}) {
  const status = page.locator(".feedback-result:visible");
  const refresh = btn("刷新");
  const spin = () => status.locator(".wait-icon").evaluate(el=>getComputedStyle(el).animationName);
  async function slowRefresh(expectedAnimation, fail = false) {
    let release;
    const wait = new Promise(resolve=>{ release = resolve });
    await page.route("**/api/state",async route=>{
      await wait;
      if (fail) await route.abort();
      else await route.continue();
    },{times:1});
    const box = await refresh.boundingBox();
    await refresh.press("Enter");
    try {
      await status.getByText("正在刷新…").waitFor();
      assert(await refresh.isDisabled());
      assert.deepEqual(await refresh.boundingBox(),box);
      assert.equal(await spin(),expectedAnimation);
    } finally { release() }
    if (fail) {
      await status.getByText(/未能读取最新状态/).waitFor();
      await btn("重试刷新").click();
    }
    await status.getByText("已刷新").waitFor();
    assert(await refresh.isEnabled());
  }
  await page.emulateMedia({reducedMotion:"no-preference"});
  await slowRefresh("drive-turn",true);
  await page.emulateMedia({reducedMotion:"reduce"});
  await slowRefresh("none");
  await page.emulateMedia({reducedMotion:"no-preference"});
  const search = page.locator(".topbar input");
  await search.fill("减少动态效果");
  await page.locator(".settings-matches button",{hasText:"界面动效"}).click();
  const motion = page.locator('[data-setting="reduceMotion"] select');
  await page.locator('[data-setting="reduceMotion"] select:focus').waitFor();
  await motion.selectOption("reduce");
  await status.getByText("个人设置已保存").waitFor();
  await page.reload();
  await page.locator('#drive[data-motion="reduce"]').waitFor();
  await slowRefresh("none");
  await motion.selectOption("system");
  await status.getByText("个人设置已保存").waitFor();
  await nav("我的文件");

  let release;
  const wait = new Promise(resolve=>{ release = resolve });
  let submissions = 0;
  const mkdir = async route => {
    if (route.request().postDataJSON().action!=="mkdir") return route.continue();
    submissions++;
    await wait;
    await route.continue();
  };
  await page.route("**/api/action",mkdir);
  await btn("新建文件夹").click();
  const submit = dialog.locator('button[type="submit"]');
  const field = dialog.locator("input");
  await field.fill("设计资料");
  const box = await submit.boundingBox();
  try {
    await submit.dblclick();
    await dialog.getByText("处理中…").waitFor();
    assert(await field.isDisabled());
    assert(await btn("取消",dialog).isDisabled());
    assert(await submit.isDisabled());
    assert.deepEqual(await submit.boundingBox(),box);
    await page.keyboard.press("Escape");
    assert(await dialog.isVisible());
    await shot("pending");
    release();
    await dialog.waitFor({state:"hidden"});
    await status.getByText("设计资料").waitFor();
    assert.equal(submissions,1);
    assert.equal(await page.locator('[data-node]').count(),1);
  } finally {
    release();
    await page.unroute("**/api/action",mkdir);
  }
  // A snapshot can arrive while a pointer is down. Releasing the pointer
  // should still select the original row, before the refresh is displayed.
  const row = page.locator("tbody [data-node]").first();
  const held = new Promise(resolve=>{ release=resolve });
  await page.route("**/api/state",async route=>{
    await held;
    await route.continue();
  },{times:1});
  const response=page.waitForResponse("**/api/state");
  await refresh.click();
  await row.hover();
  await page.mouse.down();
  try {
    release();
    await (await response).finished();
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    assert(await refresh.isDisabled());
  } finally {await page.mouse.up()}
  await status.getByText("已刷新").waitFor();
  await page.locator("tbody tr.selected").waitFor();
  await btn("关闭详情").click();

  const auto = page.locator('[data-setting="details"] input');
  await nav("个人设置");
  await auto.uncheck();
  await status.getByText("自动显示详情栏").waitFor();
  await nav("我的文件");
  await row.click();
  await page.locator(".workspace.wide .selection").waitFor();
  assert.equal(await page.locator(".details").count(),0);
  await btn("设计资料 更多").click();
  await btn("查看详情",dialog).click();
  await page.locator(".details h3",{hasText:"设计资料"}).waitFor();
  await btn("关闭详情").click();
  await nav("个人设置");
  const saved=page.waitForResponse(r=>r.url().endsWith("/api/state") && r.ok());
  await auto.check();
  await saved;
  await page.locator(".feedback.waiting").waitFor({state:"hidden"});
  await nav("我的文件");
  await page.locator(".workspace .overview").waitFor();
  console.log("浏览器验证通过：刷新失败原地重试、键盘与减少动态效果、个人设置定位、提交期间按钮稳定和双击只创建一次");
};
