const assert = require("node:assert/strict");

// The caller has just opened “新写入去重” from the global search box.
module.exports = async function adminFeedback(page) {
  const button = (scope, name) => scope.getByRole("button", {name, exact:true});
  const editor = page.locator(".admin-settings");
  const dialog = page.locator(".admin-panel dialog[open]");
  const setting = title => editor.locator(".admin-setting", {hasText:title}).locator("input");
  const read = async () => (await (await page.request.get(new URL("/api/state",page.url()).href)).json()).admin;
  const current = await read();
  const days = setting("新链接默认有效期");
  const before = current.settings.shareDays;
  const after = before === 365 ? 364 : before + 1;
  await editor.locator('[data-setting="新写入去重"] input:focus').waitFor();
  const viewport = page.viewportSize();
  await page.setViewportSize({width:340,height:295});
  await days.fill(String(after));
  await editor.locator(".modified", {hasText:"新链接默认有效期"}).waitFor();
  assert.equal(await editor.locator(".modified").count(),1);
  assert(await editor.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
  const review = () => button(editor, "保存系统设置").click();
  await review();
  assert.match(await dialog.locator(".admin-diff").innerText(),new RegExp(before+" 天 → "+after+" 天"));
  await button(dialog, "取消").click();
  assert.equal(await days.inputValue(),String(after));
  await button(editor, "撤销修改").click();
  assert.equal(await days.inputValue(),String(before));
  assert.equal((await read()).settingsRev,current.settingsRev);
  await page.setViewportSize(viewport);

  // Hold the first response long enough to inspect feedback, then fail it.
  let release;
  const waiting = new Promise(resolve => { release = resolve });
  let requests = 0;
  const failOnce = async route => {
    if (route.request().postDataJSON().action !== "adminSettings") return route.continue();
    if (++requests !== 1) return route.continue();
    await waiting;
    await route.fulfill({status:409,json:{error:"未保存，请重试。"}});
  };
  await page.route("**/api/action",failOnce);
  try {
    await days.fill(String(after));
    await review();
    await button(dialog,"保存系统设置").click();
    await dialog.getByText("正在保存系统设置…").waitFor();
    assert(await dialog.locator("button[type=submit]").isDisabled());
    assert(await button(dialog,"取消").isDisabled());
    release();
    await dialog.locator('[role="alert"]:focus').waitFor();
    assert.equal((await read()).settingsRev,current.settingsRev);
    await button(dialog,"保存系统设置").click();
    await dialog.waitFor({state:"hidden"});
    assert.equal(requests,2);
  } finally {
    release();
    await page.unroute("**/api/action",failOnce);
  }
  const updated = await read();
  assert.deepEqual(updated.settings,{...current.settings,shareDays:after});
  assert.equal(updated.settingsRev,current.settingsRev+1);
  await button(editor,"恢复默认值").click();
  assert.equal(await days.inputValue(),String(current.defaults.shareDays));
  await editor.getByText("已填入默认值，尚未保存。").waitFor();
  assert.equal((await read()).settingsRev,updated.settingsRev);
  await review();
  await button(dialog,"保存系统设置").click();
  await dialog.waitFor({state:"hidden"});
  assert.deepEqual((await read()).settings,current.defaults);
  assert.equal(await editor.locator(".modified").count(),0);
  const search = async title => {
    await page.locator(".topbar input[type=search]").fill(title);
    await page.locator(".settings-matches button",{hasText:title}).click();
    const target = page.locator('.admin-panel [data-setting="'+title+'"]:focus-within');
    await target.waitFor();
    assert(await target.evaluate(el=>el.contains(document.activeElement)),title+" 没有定位到目标");
    assert.equal(await dialog.count(),0);
  };
  await search("并行处理");
  await search("中文图文模型");
  await search("恢复演练");
  assert.equal((await read()).settingsRev,updated.settingsRev+1);
  await button(page.locator(".admin-tabs").first(),"概览").click();
  const overview = page.locator(".admin-overview");
  for(const text of ["仅本机","后台索引","计划备份","定期巡检","本机备份"]){
    await overview.getByText(text).first().waitFor();
  }
  await button(overview,"管理计划备份").click();
  await button(page,"设置计划备份").waitFor();
  await page.goBack();
  await overview.waitFor();
  await page.goForward();
  await button(page,"设置计划备份").waitFor();
  console.log("浏览器验证通过：管理员概览、深层设置定位、窄屏草稿与撤销、确认前后差异、等待反馈、失败重试和恢复默认值");
};

module.exports.backup = async function backup(page) {
  const button = (scope,name) => scope.getByRole("button",{name,exact:true});
  const row = page.locator(".admin-list-row").filter({has:button(page,"验证与演练")}).first();
  const name = await row.locator("strong").innerText();
  await button(row,"验证与演练").click();
  const panel = page.locator(".ops");
  assert.equal(await panel.locator("select").first().inputValue(),name);
  await button(panel,"恢复演练").click();
  const dialog = page.locator(".ops dialog[open]");
  await dialog.getByText(name,{exact:false}).waitFor();
  assert(await button(dialog,"取消").evaluate(el=>el===document.activeElement));
  await button(dialog,"恢复演练").click();
  await dialog.waitFor({state:"hidden"});
  await panel.getByText("恢复演练结果",{exact:true}).waitFor();
  await button(panel,"查看恢复步骤").click();
  await page.getByRole("heading",{name:"从备份恢复整站"}).waitFor();
  assert.equal(await page.locator("dialog[open]").count(),0);
  await page.goBack();
  assert.equal(await panel.locator("select").first().inputValue(),name);
  await page.goForward();
  await page.getByRole("heading",{name:"从备份恢复整站"}).waitFor();
  console.log("浏览器验证通过：指定备份核验、独立恢复演练与只读恢复步骤。");
};
