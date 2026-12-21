// Start with python3 -B tests/repo_gui.py to target a temporary repository.
const assert = require("node:assert/strict");
const {chromium} = require("playwright");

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
      job = {id: body.id, action: body.action, status: "running", log: "本轮测试",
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
  const compiler = find('#test-groups label:has(input[value="build"])');
  assert.equal(await compiler.locator(".note").last().innerText(), "需要 Rust、Cargo");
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

  job = {id: "failed", action: "full", status: "failed", log: "失败",
    modules: [row("docs", "passed"), row("build", "failed", "错误".repeat(500)),
      {...row("library", "blocked"), reason: "编译未通过"}]};
  await page.reload();
  const retry = find("#retry-tests");
  await retry.waitFor();
  assert.match(await find("#test-hint").innerText(), /局部重试/);
  await page.setViewportSize({width: 320, height: 220});
  await page.evaluate(() => document.querySelectorAll("details").forEach(el => el.open = true));
  await build.locator("button").click({trial: true});
  await page.getByText("编译未通过").waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await find("#test-jobs").selectOption("1");
  await retry.click();
  await stop.waitFor();
  assert.deepEqual(posted[2], {id: job.id, action: "test", suite: "only",
    modules: ["build", "library"], jobs: 1});

  // Module counters can reach 100% before the CLI exits.
  const snapshot = async next => {
    job = next;
    await page.reload();
    await find("#workspace").waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  };
  await snapshot({id: "fetch", action: "fetch", status: "running", log: ""});
  assert(await find("[data-action=full]").isDisabled());
  assert.match(await find("#status-text").innerText(), /下载 Cargo 依赖.*执行中/);
  assert(await find("#test-progress").isHidden());
  const full = {id: "full", action: "full", status: "running", modules: [], log: ""};
  await snapshot({...full, status: "failed", log: "操作未完成，缺少模型"});
  assert.match(await find("#test-hint").innerText(), /未能启动测试模块.*总日志/);
  assert(await find("#retry-tests").isHidden());
  assert(await find("[data-action=full]").isEnabled());
  await snapshot(full);
  assert.match(await find("#test-hint").innerText(), /正在准备测试模块/);
  full.modules = [row("docs", "passed"), row("build", "passed")];
  await find("#test-hint").filter({hasText: "正在汇总结果"}).waitFor();
  assert.match(await find("#test-summary").innerText(), /模块.*2 \/ 2/);
  assert(await find("#result.busy").isVisible());
  assert(await find("#stop-tests").isDisabled());
  await snapshot({...full, status: "failed", log: "操作未完成"});
  assert.match(await find("#test-hint.error").innerText(), /未通过.*总日志/);
  assert(await find("#retry-tests").isHidden());
  await snapshot({...full, status: "success"});
  assert(await find("#result.positive").isVisible());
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
  assert.deepEqual(await locate("nav button").allTextContents(), ["构建项目", "运行测试"]);
  assert.equal(await locate("[data-action=prepare], [data-action=import], [data-action=export]").count(), 0);
  assert(await locate("[data-action=build]").isEnabled());
  assert.match(await locate(".hero").innerText(), /cargo build --release/);
  assert(await locate("[data-action=models]").isEnabled());
  assert.equal(await locate("[data-action=models]").innerText(), "下载全部模型");
  assert.equal(await locate("[data-action=verify-models]").innerText(), "校验模型");
  assert(!(await locate("#with-tools").isChecked()));
  assert.match(await locate("#program").innerText(), /dist[\\/]cloud-drive(\.exe)?$/);
  await nav("test");
  assert(await locate("#test-jobs").isVisible());
  assert(await locate("#test-picker").isHidden());
  assert(await locate("[data-action=full]").isEnabled());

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
  await locate("#test-form select").selectOption("rust");
  await locate("#filter").fill("upload::");
  await locate("#test-form select").selectOption("ui");
  assert(await locate("#filter").isHidden() && await locate("#filter").isDisabled());
  await locate("#test-form select").selectOption("rust");
  assert.equal(await locate("#filter").inputValue(), "upload::");

  // Verify the controls without running a real build or downloading anything.
  const calls = [];
  await page.route("**/api/run", async route => {
    calls.push(route.request().postDataJSON());
    const snapshot = await page.request.get(new URL("/api/state", page.url()).href,
      {headers: {Authorization: "Bearer " + new URL(page.url()).hash.slice(1)}});
    await route.fulfill({response: snapshot});
  });
  await locate("#test-jobs").selectOption("4");
  await click("[data-action=full]");
  await wait("#refresh:enabled");
  assert.equal(calls[0].action, "full");
  assert.equal(calls[0].jobs, 4);
  await nav("build");
  await locate("summary", {hasText: "构建依赖"}).click();
  assert.equal(await locate("[data-action=doctor]").innerText(), "检查工具版本");
  assert.equal(await locate("[data-action=fetch]").innerText(), "下载 Cargo 依赖");
  for (const action of ["build", "models", "verify-models", "doctor", "fetch"]) {
    await click("[data-action=" + action + "]");
    await wait("#refresh:enabled");
    assert.deepEqual(Object.keys(calls.at(-1)).sort(), ["action", "id"]);
    assert.equal(calls.at(-1).action, action);
  }
  await locate("#with-tools").check();
  for (const action of ["models", "verify-models"]) {
    await click("[data-action=" + action + "]");
    await wait("#refresh:enabled");
    assert.deepEqual(calls.at(-1), {action, id: calls.at(-1).id, withTools: true});
  }
  await page.unroute("**/api/run");

  // A lost HTTP response after acceptance must not launch a second process.
  const posted = [];
  await page.route("**/api/run", async route => {
    posted.push(route.request().postDataJSON());
    if (posted.length > 1) return route.continue();
    const response = await route.fetch();
    await route.fulfill({response, body: "{"});
  });
  // The isolated checkout deliberately lacks the documents needed for this test.
  await nav("test");
  await locate("#test-form select").selectOption("only");
  await click("#clear-tests");
  await locate('#test-groups input[value="docs"]').check();
  const submit = locate("#test-form button[type=submit]");
  await submit.evaluate(button => {button.click(); button.click();});
  await locate("#retry", {hasText: "重试同一请求"}).waitFor();
  assert(await submit.isDisabled());
  await click("#retry");
  await wait("#result.error");
  assert.equal(posted.length, 2);
  assert.deepEqual(posted[0], posted[1]);
  assert(await locate('#test-groups input[value="docs"]').isChecked());
  assert(await submit.isEnabled());
  const log = await locate("#log").innerText();
  assert(log.trim());
  await page.unroute("**/api/run");
  await page.reload();
  await wait("#result.error");
  assert.equal(await locate("#log").innerText(), log);
  assert(await locate("[data-action=full]").isVisible(), "刷新应保留当前位置");

  for (const [width, height] of [[1280, 720], [820, 380], [512, 280], [320, 220]]) {
    await page.setViewportSize({width, height});
    for (const section of ["test", "build"]) {
      await nav(section);
      await page.evaluate(() => document.querySelectorAll("details").forEach(el => el.open = true));
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
             section + " 横向溢出 " + width);
      await locate("[data-copy=log]").click({trial: true});
    }
    await locate("[data-action=models]").click({trial: true});
    await locate("[data-action=verify-models]").click({trial: true});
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
