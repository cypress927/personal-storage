// Start with python3 -B tests/repo_gui.py to target a temporary repository.
const assert = require("node:assert/strict");
const {chromium} = require(process.env.CLOUD_DRIVE_PLAYWRIGHT || "playwright");

async function testModules(page) {
  // No Rust build or models. The HTTP server tests exercise real child processes.
  const find = selector => page.locator(selector);
  const posted = [];
  const snapshots = "**/api/state", requests = "**/api/run";
  let state, job;
  await page.route(snapshots, async route => {
    state ||= (await (await route.fetch()).json()).state;
    await route.fulfill({json: {state, job}});
  });
  const row = (id, status, log = "") => ({
    id, status, label: state.catalog.find(module => module.id === id).label,
    log, seconds: 0, reason: "", code: null
  });
  await page.route(requests, async route => {
    const body = route.request().postDataJSON();
    posted.push(body);
    if (body.action === "stop") job.stopping = true;
    else {
      job = {id: body.id, action: body.action, active: body.active, status: "running", log: "本轮测试",
        modules: [row("docs", "passed", "文档通过"), row("build", "running", "正在编译 <b>源码</b>"),
                  row("library", "waiting"), row("search", "waiting")]};
    }
    await route.fulfill({json: {state, job}});
  });
  await page.reload();
  await find("#partial > summary").click();
  await find("#test-picker").waitFor();
  const submit = find("#test-form [type=submit]");
  assert(await submit.isDisabled());
  await page.evaluate(() => document.querySelectorAll("#test-groups details").forEach(el => el.open = true));
  const check = id => find('#test-groups input[value="' + id + '"]').check();
  await check("visual");
  await check("visual-models");
  assert.match(await find("#requires").innerText(), /无需重复运行/);
  assert.match(await find("#test-groups").innerText(), /FFmpeg/);
  await find("#clear-tests").click();
  assert(await submit.isDisabled());
  await check("docs");
  await check("library");
  await check("search");
  assert.equal((await find("#requires").innerText()).match(/编译测试程序/g).length, 1);
  await find("#test-jobs").selectOption("2");
  await submit.click();
  const stop = find("#stop-tests");
  await stop.waitFor();
  assert.equal(posted[0].jobs, 2);
  assert.equal(posted[0].suite, "only");
  assert.deepEqual(posted[0].modules, ["docs", "library", "search"]);
  assert(await find("#test-jobs").isDisabled());
  await page.reload();
  await stop.waitFor();
  const build = find('#test-results [data-module="build"]');
  await build.locator("summary").click();
  await build.locator("pre").waitFor();
  assert.equal(await build.locator("pre").innerText(), "正在编译 <b>源码</b>");
  await build.locator("button").focus();
  job.modules[1].seconds = 4;
  await build.getByText("4.0 秒").waitFor();
  assert(await build.locator("button").evaluate(button => document.activeElement === button));
  assert.equal(posted.length, 1, "刷新不会重启测试");
  await stop.evaluate(button => { button.click(); button.click(); });
  await page.getByText(/已收到停止请求/).waitFor();
  assert(await stop.isDisabled());
  assert.equal(posted.length, 2);
  assert.deepEqual(posted[1], {id: job.id, action: "stop"});
  job.status = "stopped";
  job.modules = [row("docs", "passed"), row("build", "passed"), row("library", "stopped"), row("search", "stopped")];
  await find("#result.stopped").waitFor();
  assert(await find("#retry-tests").isHidden());

  job = {id: "failed", action: "full", active: state.active, status: "failed", log: "失败",
    modules: [row("docs", "passed"), row("build", "failed", "错误".repeat(500)),
      {...row("library", "blocked"), reason: "编译未通过"}]};
  await page.reload();
  const retry = find("#retry-tests");
  await retry.waitFor();
  assert.match(await find("#test-hint").innerText(), /局部重试/);
  const active = state.active;
  state.active = "changed";
  await page.reload();
  await retry.waitFor();
  assert(await retry.isDisabled());
  state.active = active;
  await page.reload();
  await retry.waitFor();
  await page.setViewportSize({width: 320, height: 220});
  await page.evaluate(() => document.querySelectorAll("details").forEach(el => el.open = true));
  await build.locator("button").click({trial: true});
  await page.getByText("编译未通过").waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await find("#test-jobs").selectOption("1");
  await retry.click();
  await stop.waitFor();
  assert.deepEqual(posted[2], {id: job.id, active, action: "test", suite: "only",
    modules: ["build", "library"], jobs: 1});

  // Module counters can reach 100% before either post-test check finishes.
  const snapshot = async next => {
    job = next;
    await page.reload();
    await find("#workspace").waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  };
  Object.assign(state, {kind: "local", platform: "x86_64-pc-windows-msvc",
    report: "2026-12-20 · test --full · 预检失败 · 读取审计未执行"});
  await snapshot({id: "prepare", action: "prepare", status: "running", log: ""});
  assert(await find("[data-action=full]").isDisabled());
  assert.match(await find("#full-info").innerText(), /正在获取本机环境/);
  assert.match(await find("#latest summary").innerText(), /历史/);
  assert.match(await find("#audit-info").innerText(), /x64 Python.*MSBuild Tracker/);
  assert(await find("#test-progress").isHidden());
  const full = {id: "full", action: "full", active, status: "running", modules: [],
    log: "正在启动读取审计"};
  await snapshot({...full, status: "failed", log: "读取审计未通过 · 找不到 Tracker"});
  assert.match(await find("#test-hint").innerText(), /读取审计未通过.*总日志/);
  assert(await find("#retry-tests").isHidden());
  assert(await find("[data-action=full]").isEnabled());
  await snapshot({...full, status: "failed", log: "上次执行 test --full · 读取审计未通过\n操作未完成，缺少模型"});
  assert.match(await find("#test-hint").innerText(), /未能启动测试模块/);
  Object.assign(state, {kind: "imported", name: "offline.zip", platform: "aarch64-apple-darwin"});
  await snapshot(full);
  assert.match(await find("#audit-info").innerText(), /sandbox-exec/);
  assert.match(await find("#test-hint").innerText(), /正在启动读取审计/);
  full.log += "\n正在校验和准备 1234";
  await snapshot(full);
  assert.match(await find("#test-hint").innerText(), /正在审计依赖来源/);
  assert.match(await find("#full-info").innerText(), /不能再次导出/);
  full.modules = [row("docs", "passed"), row("build", "passed")];
  full.log += "\n正在核对读取审计证据";
  await find("#test-hint").filter({hasText: "正在核对读取审计"}).waitFor();
  assert.match(await find("#test-summary").innerText(), /模块.*2 \/ 2/);
  assert(await find("#result.busy").isVisible());
  assert(await find("#stop-tests").isDisabled());
  await snapshot({...full, status: "failed", log: full.log + "\n读取审计未通过"});
  assert.match(await find("#test-hint.error").innerText(), /读取审计未通过/);
  assert(await find("#retry-tests").isHidden());
  state.platform = "x86_64-unknown-linux-gnu";
  full.log += "\n读取审计通过\n正在复核测试使用的全部材料和源码";
  await snapshot(full);
  assert.match(await find("#audit-info").innerText(), /strace/);
  assert.match(await find("#test-hint").innerText(), /正在复核/);
  await snapshot({...full, status: "failed", log: full.log + "\n操作未完成，材料不一致"});
  assert.match(await find("#test-hint.error").innerText(), /复核.*总日志/);
  assert(await find("#retry-tests").isHidden());
  await snapshot({...full, status: "success", log: "导入的环境包复测通过"});
  assert.match(await find("#test-hint").innerText(), /读取审计.*复核.*通过/);
  assert(await find("#export-form button").isDisabled());
  await page.unroute(requests);
  await page.unroute(snapshots);
  await page.setViewportSize({width: 1280, height: 720});
  await page.reload();
  await find("#workspace").waitFor();
}

async function exercise(page) {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const locate = (selector, options) => page.locator(selector, options);
  const nav = name => locate("nav [data-page=" + name + "]").click();
  const click = selector => locate(selector).click();
  const wait = selector => locate(selector).waitFor();
  page.setDefaultTimeout(8000);
  await page.goto(process.env.REPO_GUI_URL);
  await wait("#workspace");
  assert.deepEqual(await locate("nav button").allTextContents(), ["获取环境", "全面测试", "构建项目", "导出环境"]);
  assert.equal(await locate("[data-action=remove], [data-action=use], [data-action=purge]").count(), 0);
  assert(await locate("[data-action=prepare]").isVisible());
  assert(await locate("[data-action=build]").isDisabled());
  await nav("test");
  assert(await locate("#test-jobs").isVisible());
  assert(await locate("#test-picker").isHidden());
  assert(await locate("[data-action=full]").isDisabled());
  assert(await locate("#export-form button").isDisabled());

  await testModules(page);
  // Run a small module through the real scheduler in the throwaway checkout.
  await click("#partial > summary");
  await click("#test-groups details:first-child summary");
  await locate('#test-groups input[value="repo"]').check();
  await click("#test-form [type=submit]");
  await wait("#result.positive");
  await click('#test-results [data-module="repo"] summary');
  await locate("#test-results pre", {hasText: "仓库工具测试样例通过"}).waitFor();
  assert.equal(await locate("#test-results details").count(), 1);
  assert(await locate("#export-form button").isDisabled());
  await locate("#test-form select").selectOption("rust");
  await locate("#filter").fill("upload::");
  await locate("#test-form select").selectOption("ui");
  assert(await locate("#filter").isHidden() && await locate("#filter").isDisabled());
  await locate("#test-form select").selectOption("rust");
  assert.equal(await locate("#filter").inputValue(), "upload::");

  // UI transitions only. Server tests check the actual eligibility of each operation.
  const fixture = "**/api/{state,refresh,run}";
  const calls = [];
  let mock;
  await page.route(fixture, async route => {
    mock ||= (await (await route.fetch()).json()).state;
    if (route.request().url().endsWith("/run")) calls.push(route.request().postDataJSON());
    await route.fulfill({json: {state: mock, job: null}});
  });
  const refresh = async () => {
    await click("#refresh");
    await wait("#refresh:enabled");
  };
  await refresh();
  Object.assign(mock, {active: "a".repeat(64), kind: "local", name: "本机环境", acquired: "2026-12-20T00:00:00Z",
                       canExport: false, reason: "需要通过全面测试"});
  await refresh();
  await nav("export");
  assert(await locate("#export-form").isHidden());
  await click("#before-export [data-page=test]");
  await locate("#test-jobs").selectOption("4");
  await click("[data-action=full]");
  await wait("#refresh:enabled");
  assert.equal(calls[0].action, "full");
  assert.equal(calls[0].jobs, 4);
  mock.canExport = true;
  await refresh();
  await nav("export");
  assert.equal(await locate("#name").inputValue(), "cloud-drive-" + mock.version + "-" + mock.platform);
  await locate("#name").fill("environment.zip");
  await click("#export-form button");
  await wait("#refresh:enabled");
  assert.equal(calls[1].name, "environment");
  assert.equal(calls[1].action, "export");

  Object.assign(mock, {kind: "imported", name: "offline.zip", canExport: false});
  await refresh();
  assert(await locate("#export-form").isHidden());
  assert.match(await locate("#reason").innerText(), /不能再次导出/);
  assert(await locate("[data-action=full]").isEnabled(), "交付包可以复测");
  // A fresh tab with a usable environment starts on Build and exposes reacquisition.
  await page.evaluate(() => history.replaceState(null, ""));
  await page.reload();
  await wait("[data-action=build]:enabled");
  assert.match(await locate("#environment-name").innerText(), /offline.zip/);
  await click("[data-action=build]");
  await wait("#refresh:enabled");
  assert.equal(calls[2].action, "build");
  assert.equal(calls[2].active, mock.active);
  await click("#current [data-page=acquire]");
  assert.equal(await locate("[data-action=prepare]").innerText(), "重新获取本机环境");
  assert.equal(await locate("#import-form button").innerText(), "导入环境包");
  assert.match(await locate("#import-info").innerText(), /重新导入同一 ZIP/);
  await locate("#offline").check();
  await click("[data-action=prepare]");
  await wait("#refresh:enabled");
  assert.equal(calls[3].action, "prepare");
  assert.equal(calls[3].offline, true);
  const path = locate("#archive");
  await path.fill("C:/external/source.zip");
  mock.files.push("resources/other.zip");
  await refresh();
  assert.equal(await path.inputValue(), "C:/external/source.zip");
  await click("#import-form button");
  await wait("#refresh:enabled");
  assert.equal(calls[4].action, "import");
  assert.equal(calls[4].path, "C:/external/source.zip");
  mock.kind = "invalid";
  await refresh();
  assert(await locate("[data-action=full]").isDisabled());
  assert(await locate("[data-action=build]").isDisabled());
  assert(await locate("[data-action=prepare]").isEnabled());
  await page.unroute(fixture);
  await refresh();
  await path.fill("not-a-zip");
  await click("#import-form button[type=submit]");
  await wait("#problem");
  assert.match(await locate("#problem-text").innerText(), /ZIP/);
  assert.equal(await path.inputValue(), "not-a-zip");

  // A lost HTTP response after acceptance must not launch a second process.
  const posted = [];
  await page.route("**/api/run", async route => {
    posted.push(route.request().postDataJSON());
    if (posted.length > 1) return route.continue();
    const response = await route.fetch();
    await route.fulfill({response, body: "{"});
  });
  await locate("#files").selectOption({index: 1});
  const submit = locate("#import-form button[type=submit]");
  await submit.evaluate(button => {button.click(); button.click();});
  await locate("#retry", {hasText: "重试同一请求"}).waitFor();
  assert(await submit.isDisabled());
  await click("#retry");
  await wait("#result.error");
  assert.equal(posted.length, 2);
  assert.deepEqual(posted[0], posted[1]);
  assert.match(await path.inputValue(), /坏包\.zip/);
  assert(await submit.isEnabled());
  const log = await locate("#log").innerText();
  assert(log.trim());
  await page.unroute("**/api/run");
  await page.reload();
  await wait("#result.error");
  assert.equal(await locate("#log").innerText(), log);
  assert(await path.isVisible(), "刷新应保留当前位置");

  for (const [width, height] of [[1280, 720], [820, 380], [512, 280], [320, 220]]) {
    await page.setViewportSize({width, height});
    for (const section of ["acquire", "test", "export", "build"]) {
      await nav(section);
      await page.evaluate(() => document.querySelectorAll("details").forEach(el => el.open = true));
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
             section + " 横向溢出 " + width);
      await locate("[data-copy=log]").click({trial: true});
    }
    await click("[data-action=clean]");
    await wait("dialog[open]");
    await locate("#confirm").click({trial: true});
    await page.keyboard.press("Escape");
    assert(await locate("dialog").isHidden());
  }
  await click("[data-action=clean]");
  await click("#confirm");
  await wait("#result.positive");
  await click("#refresh");
  await wait("#copy-feedback");
  await click("[data-action=exit]");
  await wait("#loading");
  assert.match(await locate("#loading").innerText(), /已退出/);
  assert.deepEqual(errors, []);
}

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    await exercise(await browser.newPage({reducedMotion: "reduce"}));
    console.log("仓库界面测试通过");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
