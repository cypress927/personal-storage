"use strict";

// The server owns the environment choice and the latest job, including across reloads.
const $ = (selector, root = document) => root.querySelector(selector);
const all = (selector, root = document) => root.querySelectorAll(selector);
const labels = {
  build: "构建发布版", debug: "构建调试版", doctor: "检查环境", prepare: "准备完整环境",
  full: "全面测试", test: "局部测试", import: "导入环境", export: "导出环境", use: "切换环境",
  verify: "校验环境", purge: "清理部署副本", remove: "删除环境", clean: "清理编译产物",
  "clean-cache": "清理依赖缓存", "git-status": "工作区状态", "git-log": "最近提交",
  "git-branches": "分支列表", exit: "退出", refresh: "刷新", stop: "停止测试"
};
const components = {
  rust: "Rust", cargo: "Cargo 依赖", v8: "V8", node: "Node.js", playwright: "Playwright",
  browser: "Chromium", faces: "人脸模型", clip: "图文模型", ffmpeg: "FFmpeg",
  speech: "语音工具与模型", rclone: "备份助手", fixtures: "真实样本", clt: "命令行工具",
  "windows-sdk": "Windows SDK", msvc: "MSVC", "macos-sdk": "macOS SDK"
};
const system = {id: "system", kind: "system"};
const names = {system: "本机工具", prepared: "开发环境", verified: "已导入环境", invalid: "不可用环境"};
let state, job, pending, retryRequest, pollTimer;
let trigger;
let sequence = 0;
const tests = setupTests();

function navigate(page, focus = true) {
  const button = $('nav [data-page="' + page + '"]');
  if (!button) return;
  for (const link of all("nav button")) {
    if (link === button) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  for (const view of all("[data-view]")) view.hidden = view.dataset.view !== page;
  $("#parallelism").hidden = page !== "developer";
  $("#title").textContent = button.textContent;
  document.title = button.textContent + " · 个人网盘仓库工具";
  if (focus) {
    $("#title").focus({preventScroll: true});
    window.scrollTo(0, 0);
  }
}

for (const button of all("[data-page]")) {
  button.onclick = () => {
    const page = button.dataset.page;
    if (page !== history.state?.page) history.pushState({page}, "");
    navigate(page);
  };
}
window.onpopstate = () => navigate(history.state?.page || "build");
navigate(history.state?.page || "build", false);

function activePackage() {
  if (state.active === "system") return system;
  return state.packages.find(item => item.id === state.active) || {kind: "invalid", id: state.active};
}

function packageName(item) {
  return names[item.kind] + (item.id && item !== system ? " · " + item.id.slice(0, 10) : "");
}

function badge(element, text, tone = "") {
  element.textContent = text;
  element.className = "badge " + tone;
}

// Keep open details and keyboard focus when unrelated operations update the snapshot.
function renderPackages() {
  const container = $("#packages");
  const rows = new Map(Array.from(container.children, row => [row.dataset.key, row]));
  for (const item of [system, ...state.packages]) {
    const row = rows.get(item.id) || $("#environment").content.firstElementChild.cloneNode(true);
    rows.delete(item.id);
    const active = item.id === state.active;
    row.dataset.key = item.id;
    $("h3", row).textContent = packageName(item);
    $(".badge", row).hidden = !active;
    $("[data-action=use]", row).hidden = active || !!item.error;
    $("[data-action=verify]", row).hidden = item === system;
    $("details", row).hidden = item === system;
    if (item === system) {
      $(".note", row).textContent = "使用本机开发工具，缺少依赖时允许联网获取。";
    } else {
      const size = (item.size / 1024 ** 2).toLocaleString("zh-CN", {maximumFractionDigits: 1}) + " MiB";
      $(".note", row).textContent = [item.target, item.size && size, item.tested && "测试于 " + item.tested]
        .filter(Boolean).join(" · ");
      $(".meta", row).textContent = "环境编号  " + item.id + (item.source ? "\n测试源码  " + item.source : "");
      $(".error", row).textContent = item.error;
      $(".active-hint", row).hidden = !active;
    }
    if (!row.parentNode) container.append(row);
  }
  for (const row of rows.values()) row.remove();
}

function renderState(next) {
  if (!state) $("#name").value = "environment-" + next.version;
  if (!state) tests.load(next.catalog);
  state = next;
  const item = activePackage();
  const windows = state.platform.includes("windows");
  $("#root").textContent = state.root;
  $("#platform").textContent = state.platform;
  $("#version").textContent = "v" + state.version;
  $("#program").textContent = state.program;
  $("#command").textContent = windows ? ".\\dist\\cloud-drive.exe" : "./dist/cloud-drive";
  badge($("#built"), state.built ? "已有程序" : "尚未构建", state.built ? "positive" : "");
  $("#warning").textContent = state.warning;
  $("#warning").hidden = !state.warning;
  for (const name of all(".environment-name")) name.textContent = packageName(item);
  $(".hero [data-page]").firstChild.textContent = item === system ? "导入完整环境" : "切换环境";
  $("#build-info").textContent = {
    system: "已有环境包？导入后即可离线构建。使用本机工具时允许联网。",
    prepared: "使用本机准备的完整环境离线构建。",
    verified: "使用已通过全面测试的完整环境离线构建。",
    invalid: "请先重新导入完整环境，或切换到可用环境。"
  }[item.kind];
  $("#full-info").textContent = {
    system: "请先准备完整环境。",
    prepared: "对当前开发环境运行全部测试，通过后才可导出。",
    verified: "可以复测导入的交付包。发布新环境需要从本机准备并全面测试。",
    invalid: "请先切换到可用的完整环境。"
  }[item.kind];
  $("#report").textContent = state.report && "最近报告 · " + state.report;
  $("#native-notice").textContent = windows ?
    "准备和导出会包含 MSVC、Windows SDK 及所选 SDK 目录里的附加配置和日志。请先检查目录和许可。" :
    state.components.includes("clt") ? "环境会包含 Apple 命令行工具和 SDK，请在许可范围内使用。" : "";
  $("#components").textContent = state.components.map(key => components[key] || key).join("、");
  const options = $("#exports");
  options.hidden = !state.exports.length;
  options.replaceChildren(new Option("选择已导出的 ZIP", ""), ...state.exports.map(path => new Option(path, path)));
  renderPackages();
  $("#workspace").hidden = false;
}

function running() {
  return job?.status === "running";
}

function setControls() {
  const unavailable = !state || pending || running() || retryRequest;
  for (const button of all("[data-action], button[type=submit]")) {
    button.disabled = Boolean(unavailable);
  }
  $("#refresh").disabled = Boolean(pending || running() || retryRequest);
  $("#refresh").setAttribute("aria-busy", String(pending?.action === "refresh"));
  $("#retry").disabled = Boolean(pending);
  $("#confirm").disabled = Boolean(unavailable);
  const item = state && activePackage();
  tests.controls(Boolean(unavailable || item.kind === "invalid" || item.error));
  if (trigger) {
    trigger.toggleAttribute("data-progress", Boolean(pending || running()));
    if (!pending && !running() && !retryRequest) trigger = null;
  }
  if (unavailable) return;
  for (const button of all("[data-action=remove]")) {
    button.disabled = button.closest("article").dataset.key === state.active;
  }
  for (const button of all("[data-action=build], [data-action=debug]")) {
    button.disabled = item.kind === "invalid" || !!item.error;
  }
  $("[data-action=full]").disabled = item === system || item.kind === "invalid" || !!item.error;
  $("#export-form button").disabled = !state.canExport;
}

function status(text, tone = "") {
  $("#status").dataset.tone = tone;
  if ($("#status-text").textContent !== text) $("#status-text").textContent = text;
}

function renderJob(next) {
  const log = $("#log");
  const completed = job?.id === next?.id && running() && next.status !== "running";
  const follow = next?.id !== job?.id || log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  job = next;
  tests.render();
  $("#reason").textContent = running() && job.action === "full" ? "正在全面测试，等待结果。" :
    state.canExport ? "全面测试已通过。导出前会再次核对源码和资源。" : state.reason;
  if (!job) {
    status("就绪");
    return;
  }
  const tone = {running: "busy", failed: "error", success: "positive", stopped: "stopped"}[job.status];
  const result = labels[job.action] + " · " + {
    running: job.stopping ? "正在停止" : "执行中", failed: "失败", success: "成功", stopped: "已停止"
  }[job.status];
  status(result, tone);
  if (completed && $("#status").getBoundingClientRect().bottom <= 0) feedback(result);
  badge($("#result"), result, tone);
  $("#empty").hidden = true;
  log.hidden = false;
  const text = job.log || (running() ? "操作已受理，等待输出…" : "退出码 " + job.code);
  if (log.textContent !== text) {
    log.textContent = text;
    if (follow) log.scrollTop = log.scrollHeight;
  }
  $("[data-copy=log]").disabled = !job.log;
}

function showProblem(message, request) {
  $("#problem-text").textContent = message;
  $("#problem").hidden = false;
  retryRequest = request;
  $("#retry").textContent = request ? "重试同一请求" : "重新读取状态";
  status(request ? "结果待确认" : "查看错误", "error");
  if ($("#status").getBoundingClientRect().bottom <= 0) feedback("请在页面顶部查看错误并重试");
}

async function api(endpoint, body) {
  const headers = {Authorization: "Bearer " + location.hash.slice(1)};
  if (body) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch("/api/" + endpoint, {
      method: body ? "POST" : "GET", body: JSON.stringify(body), headers,
      cache: "no-store", signal: controller.signal
    });
    const output = await response.json();
    if (!response.ok) throw Object.assign(new Error(output.error), {rejected: true});
    return output;
  } finally {
    clearTimeout(timeout);
  }
}

// A poll that started before a click cannot replace its result. On a lost response,
// explicitly replay exactly the same request ID, never a newly constructed operation.
async function update(endpoint = "state", body) {
  clearTimeout(pollTimer);
  const current = ++sequence;
  const request = endpoint === "run" ? body : null;
  if (body) {
    pending = request || {action: "refresh"};
    status(labels[pending.action] + " · 提交中", "busy");
    setControls();
  }
  let output;
  try {
    output = await api(endpoint, body);
  } catch (error) {
    if (current !== sequence) return;
    pending = null;
    $("#loading").hidden = true;
    if (error.rejected) {
      showProblem(error.message);
    } else if (request) {
      showProblem(labels[request.action] + "的结果尚未确认。重试将沿用同一请求编号，避免重复执行。", request);
    } else {
      showProblem("无法连接本机仓库工具。请检查终端中的服务是否仍在运行，重新读取状态不会重复提交操作。");
    }
    setControls();
    return;
  }
  if (current !== sequence) return;
  $("#problem").hidden = true;
  $("#loading").hidden = true;
  pending = retryRequest = null;
  if (output.ok) {
    $("#workspace").hidden = true;
    $(".header-actions").hidden = true;
    $("#loading").hidden = false;
    $("#loading").textContent = "已退出仓库工具。可以关闭此页面，重新使用时请再次运行 repo.py。";
    return;
  }
  if (JSON.stringify(state) !== JSON.stringify(output.state)) renderState(output.state);
  renderJob(output.job);
  if (endpoint === "refresh") feedback("已刷新仓库状态");
  setControls();
  pollTimer = setTimeout(() => update(), running() ? 800 : 5000);
}

function submit(button, action, options = {}) {
  if (pending || running() || retryRequest) return;
  trigger = button;
  update("run", {id: crypto.randomUUID(), active: state.active, action, ...options});
}

const dialog = $("dialog");
const effects = {
  clean: () => "删除 .work/target/ 和 " + state.program + "。运行数据、模型、助手和依赖缓存会保留。",
  "clean-cache": () => "删除 .work/cargo/registry/ 与 .work/cargo/.rusty_v8/。保留编译产物和完整环境。",
  purge: key => "删除环境 " + key + " 的展开副本。保留原包，下次使用时重新展开。",
  remove: key => "删除环境 " + key + " 的仓库内原包与部署副本。保留已导出的 ZIP 和网盘数据。"
};

function perform(button) {
  const action = button.dataset.action;
  const key = button.closest("article")?.dataset.key;
  const options = key ? {key} : {};
  if (action === "prepare") options.offline = $("#offline").checked;
  if (action === "full") tests.options(options);
  if (!effects[action]) return submit(button, action, options);
  $("#question").textContent = "确认" + labels[action] + "？";
  $("#effect").textContent = effects[action](key);
  $("#confirm").textContent = labels[action];
  $("#confirm").onclick = () => {
    dialog.close();
    submit(button, action, {...options, confirmed: true});
  };
  dialog.showModal();
}

$("#cancel").onclick = () => dialog.close();
document.addEventListener("click", event => {
  const button = event.target.closest("button[data-action]");
  if (button && !button.disabled) perform(button);
});
$("#exports").onchange = event => {
  if (event.target.value) $("#archive").value = event.target.value;
  event.target.value = "";
};
for (const form of all("form")) {
  form.onsubmit = event => {
    event.preventDefault();
    const options = Object.fromEntries(new FormData(form));
    for (const name of Object.keys(options)) options[name] = options[name].trim();
    if (form.id === "test-form") tests.options(options);
    if (options.name) options.name = options.name.replace(/\.zip$/i, "");
    submit($("button[type=submit]", form), form.id.split("-")[0], options);
  };
}
$("#status").onclick = () => {
  const target = $("#problem").hidden ? $("#activity") : $("#retry");
  target.focus({preventScroll: true});
  target.scrollIntoView({block: "start"});
};
$("#retry").onclick = () => retryRequest ? update("run", retryRequest) : update();
$("#refresh").onclick = () => update("refresh", {});

let feedbackTimer;
function feedback(message) {
  clearTimeout(feedbackTimer);
  $("#copy-feedback").textContent = message;
  feedbackTimer = setTimeout(() => { $("#copy-feedback").textContent = ""; }, 2400);
}

async function copyText(text, message) {
  try {
    await navigator.clipboard.writeText(text);
    feedback(message);
  } catch {
    feedback("复制失败，请手动选择文字并复制");
  }
}

for (const button of all("[data-copy]")) {
  button.onclick = () => copyText($("#" + button.dataset.copy).textContent,
    button.dataset.copy === "log" ? "已复制日志" : "已复制路径");
}

setControls();
update();
