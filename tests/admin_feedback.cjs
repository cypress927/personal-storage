const assert = require("node:assert/strict");

// Use only the existing loopback page and simulated LAN state. No request here
// can change the real site's listener or open a connection to the sample IPs.
async function accessScope(page) {
  const origin = new URL(page.url()).origin;
  const state = await (await page.request.get(origin+"/api/state")).json();
  const tab = await page.context().browser().newPage({
    storageState: await page.context().storageState(),
    viewport: {width:320,height:240}
  });
  const button = (name, scope=tab) => scope.getByRole("button", {name,exact:true});
  const panel = tab.locator('[data-setting="访问范围"]');
  const url = panel.locator(".lan-address code");
  const requests = [];
  let account = "waiting";
  let ip = "192.168.1.55";
  let lan = "http://"+ip+":7878";
  try {
    tab.setDefaultTimeout(6000);
    await tab.addInitScript(() => {
      // API availability on plain HTTP differs from the loopback secure context.
      Object.defineProperty(navigator,"clipboard",{value:undefined,configurable:true});
      Object.defineProperty(crypto,"randomUUID",{value:undefined});
    });
    await tab.route("**/api/state", route => {
      const remote = account !== "local";
      const json = account === "waiting" || account === "anonymous"
        ? {setup:false,setupPending:account==="waiting",remote}
        : {...state,remote,lan,lanIp:remote?undefined:ip,lanRevision:lan?"active":""};
      return route.fulfill({json});
    });
    await tab.route("**/api/action", route => {
      const payload = route.request().postDataJSON();
      if (payload.action === "login") account = "remote";
      else if (payload.action === "localAccess") {
        requests.push(payload);
        if (requests.length === 1) return route.fulfill({status:409,json:{error:"端口已占用"}});
        lan = payload.address ? "http://"+payload.address : "";
      } else return route.abort();
      return route.fulfill({json:{ok:true}});
    });
    await tab.goto(origin);
    await tab.getByRole("heading",{name:"等待创建管理员账号"}).waitFor();
    assert.equal(await tab.locator("form").count(),0);
    await button("刷新状态").click();
    await tab.getByText(/已刷新，仍在等待/).waitFor();
    account = "anonymous";
    await button("刷新状态").click();
    await tab.getByText(/HTTP 不加密/).waitFor();
    await tab.locator("[autocomplete=username]").fill("test");
    await tab.locator("[type=password]").fill("test-1234");
    await button("登录").click();
    await tab.locator(".profile").click();
    await button("管理员",tab.locator("dialog[open]")).click();
    await button("管理访问范围").click();
    await panel.getByText(/请在网盘主机/).waitFor();
    assert.equal(await url.innerText(),lan);
    assert.equal(await button("关闭局域网访问").count(),0);
    await button("复制局域网地址").click();
    await panel.getByText(/请手动复制/).waitFor();
    assert.equal(await tab.evaluate(() => getSelection().toString()),lan);

    account = "local";
    lan = "";
    await tab.goto(origin+"/?local#admin/0");
    await button("管理访问范围").click();
    const address = panel.getByLabel("本机私有 IPv4 地址");
    const port = panel.getByLabel("端口");
    const consent = panel.getByRole("checkbox");
    const enable = button("开启局域网访问");
    assert.equal(await address.inputValue(),ip);
    assert.equal(await port.inputValue(),new URL(origin).port);
    assert(await enable.isDisabled());
    await consent.check();
    await address.fill("10.1.2.3");
    await port.fill("8181");
    assert(!await consent.isChecked());
    ip = "192.168.1.56";
    await button("刷新状态",panel).click();
    await panel.getByText(/192\.168\.1\.56/).waitFor();
    assert.equal(await address.inputValue(),"10.1.2.3");
    assert.equal(await port.inputValue(),"8181");
    assert(await panel.evaluate(el => el.scrollWidth <= el.clientWidth+1));
    await consent.check();
    await enable.click();
    await panel.getByText("端口已占用").waitFor();
    assert.equal(requests[0].address,"10.1.2.3:8181");
    assert.equal(requests[0].confirm,true);
    assert.equal(await port.inputValue(),"8181");
    await enable.click();
    await panel.getByText("已开启局域网访问。").waitFor();
    assert.equal(requests[1].key,requests[0].key);
    assert.equal(await url.innerText(),"http://10.1.2.3:8181");
    assert(await panel.evaluate(el => el.scrollWidth <= el.clientWidth+1));
    await tab.evaluate(() => Object.defineProperty(navigator,"clipboard",{value:{
      writeText: async text => { window.copied = text; }
    }}));
    await button("复制局域网地址").click();
    await panel.getByText("已复制局域网地址。").waitFor();
    assert.equal(await tab.evaluate(() => window.copied),lan);
    await button("关闭局域网访问").click();
    await panel.getByText(/已关闭局域网访问/).waitFor();
    assert.equal(requests.length,3);
    assert.equal(requests[2].previous,"10.1.2.3:8181");
    assert.equal(requests[2].revision,"active");
    assert.equal(requests[2].address,"");
    assert(!await consent.isChecked());
    assert(await enable.isDisabled());
    ip = "";
    await tab.reload();
    await panel.getByText(/未检测到推荐地址/).waitFor();
    assert.equal(await address.inputValue(),"");
    await tab.locator(".topbar input[type=search]").fill("局域网");
    await tab.locator(".settings-matches button",{hasText:"访问范围"}).click();
    await tab.locator('[data-setting="访问范围"]:focus').waitFor();
    console.log("浏览器验证通过：局域网等待与登录、地址建议与手填、重试、复制及窄屏访问控制");
  } finally { await tab.close() }
}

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
  await accessScope(page);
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
