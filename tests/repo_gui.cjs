// Start with python3 -B tests/repo_gui.py to target a temporary repository.
const assert = require("node:assert/strict");
const {chromium} = require(process.env.CLOUD_DRIVE_PLAYWRIGHT || "playwright");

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
  await nav("developer");
  assert(await locate("[data-action=full]").isDisabled());
  assert(await locate("#export-form button").isDisabled());

  await locate("#filter").fill("upload::");
  await locate("#test-form select").selectOption("ui");
  assert(await locate("#filter").isHidden() && await locate("#filter").isDisabled());
  await locate("#test-form select").selectOption("rust");
  assert.equal(await locate("#filter").inputValue(), "upload::");

  // UI permission transitions only. The server tests make the trust decision independently.
  const snapshot = "**/api/refresh";
  let kind = "prepared", canExport = true;
  await page.route(snapshot, async route => {
    const response = await route.fetch();
    const json = await response.json();
    const item = {id: "a".repeat(64), kind, size: 200, target: json.state.platform};
    Object.assign(json.state, {packages: [item], active: item.id, canExport});
    await route.fulfill({response, json});
  });
  await click("#refresh");
  await wait("#export-form button:enabled");
  kind = "verified";
  canExport = false;
  await click("#refresh");
  await wait("#refresh:enabled");
  assert(await locate("#export-form button").isDisabled());
  assert(await locate("[data-action=full]").isEnabled(), "交付包可以复测");
  assert(await locate("[data-action=remove]").last().isDisabled(), "使用中的环境不能删除");
  await page.unroute(snapshot);
  await nav("environments");
  const path = locate("#archive");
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
  await locate("#exports").selectOption({index: 1});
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
    for (const section of ["build", "environments", "developer", "git", "cleanup"]) {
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
  await click("[data-action=clean-cache]");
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
