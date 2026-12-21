"use strict";

// The server owns the environment choice and the latest job, including across reloads.
const $ = (selector, root = document) => root.querySelector(selector);
const all = (selector, root = document) => root.querySelectorAll(selector);
const labels = {
  prepare: "获取本机环境", import: "导入环境包", full: "全面测试", test: "局部测试",
  build: "构建项目", clean: "清理中间文件", export: "导出环境包",
  exit: "退出", refresh: "刷新", stop: "停止测试"
};
const components = {
  rust: "Rust", cargo: "Cargo 依赖", v8: "V8", node: "Node.js", playwright: "Playwright",
  browser: "Chromium", faces: "人脸模型", clip: "图文模型", ffmpeg: "FFmpeg",
  speech: "语音工具与模型", rclone: "备份助手", fixtures: "真实样本", clt: "命令行工具",
  "windows-sdk": "Windows SDK", msvc: "MSVC", "macos-sdk": "macOS SDK"
};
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
  $("#current [data-page=acquire]").hidden = page === "acquire";
  $("#current [data-page=build]").hidden = page !== "acquire" || !ready();
  $("#title").textContent = button.textContent;
  document.title = button.textContent + " · 个人网盘仓库工具";
  if (focus) {
    $("#copy-feedback").textContent = "";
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
window.onpopstate = () => navigate(history.state?.page || "acquire");

function ready() {
  return state?.kind === "local" || state?.kind === "imported";
}

function badge(element, text, tone = "") {
  element.textContent = text;
  element.className = "badge " + tone;
}

function renderState(next) {
  const first = !state;
  state = next;
  const imported = state.kind === "imported";
  const windows = state.platform.includes("windows");
  if (first) {
    tests.load(state.catalog);
    const initial = Array.from(all("nav button"), button => button.dataset.page).includes(history.state?.page)
      ? history.state.page : ready() ? "build" : "acquire";
    history.replaceState({page: initial}, "");
    navigate(initial, false);
    $("#name").value = "cloud-drive-" + state.version + "-" + state.platform;
  }

  $("#root").textContent = state.root;
  $("#platform").textContent = state.platform;
  $("#version").textContent = "v" + state.version;
  $("#program").textContent = state.program;
  $("#command").textContent = windows ? ".\\dist\\cloud-drive.exe" : "./dist/cloud-drive";
  badge($("#built"), state.built ? "已有程序" : "尚未构建", state.built ? "positive" : "");
  $("#warning").textContent = state.warning;
  $("#warning").hidden = !state.warning;

  $("#environment-name").textContent = {
    none: "尚未获取", invalid: "当前环境不可用", local: "本机环境", imported: "已导入 · " + state.name
  }[state.kind];
  const date = new Date(state.acquired);
  $("#environment-info").textContent = ready()
    ? [state.acquired && !isNaN(date) && date.toLocaleString("zh-CN"), "可离线构建"].filter(Boolean).join(" · ")
    : state.kind === "invalid" ? "请重新获取本机环境或重新导入环境包。"
      : "任选一种方式获取环境，即可构建项目。";
  $("#current [data-page=acquire]").textContent = ready() ? "重新获取或更换" : "获取环境";
  $("#current [data-page=build]").hidden = history.state.page !== "acquire" || !ready();
  $("[data-action=prepare]").textContent = state.kind === "none" ? "获取本机环境" : "重新获取本机环境";
  $("#import-info").textContent = imported
    ? "可重新导入同一 ZIP 恢复环境，也可选择其他 ZIP。"
    : "选择可信来源的 ZIP，导入后即可离线构建。";
  $("#native-notice").textContent = windows ?
    "包括 MSVC、Windows SDK 及 SDK 目录中的附加配置和日志。请先检查目录和许可。" :
    state.components.includes("clt") ? "包括 Apple 命令行工具和 SDK，请在许可范围内使用。" : "";
  $("#components").textContent = state.components.map(key => components[key] || key).join("、");
  $("#acquire-note").hidden = !ready();

  // Refresh the choices without ever changing the path the user has typed.
  const files = $("#files");
  files.hidden = !state.files.length;
  files.replaceChildren(new Option("从仓库选择 ZIP", ""), ...state.files.map(path => new Option(path, path)));
  $("#build-info").textContent = ready() ? "使用当前环境构建，完成后在 dist 目录中启动程序。" : "请先获取环境。";
  const auditTool = windows ? "Windows 需独立的 x64 Python 和 MSBuild Tracker。" :
    state.platform.includes("darwin") ? "macOS 需系统自带的 sandbox-exec。" : "Linux 需安装 strace。";
  $("#audit-info").textContent = "读取审计会核对编译和测试实际使用的依赖来源。" + auditTool;
  $("#partial-info").textContent = state.kind === "invalid" ? "请先重新获取环境。" :
    (ready() ? "使用当前环境。" : "尚未获取环境，局部测试使用本机工具。") + "局部测试不执行读取审计，不能代替导出前的全面测试。";
  $("#latest").hidden = !state.report;
  $("#report").textContent = state.report;
  $("#workspace").hidden = false;
}

// The server refreshes eligibility when a job ends. A new full test revokes the previous result on start.
function renderExport() {
  const local = state.kind === "local";
  const testing = running() && job.action === "full";
  let reason = state.reason;
  if (state.kind === "imported") reason = "已导入的环境包不能再次导出，请直接使用原 ZIP 文件。";
  else if (!local) reason = "请先从本机获取环境并运行全面测试。";
  else if (testing) reason = "正在全面测试，通过后可导出本机环境。";
  else if (state.canExport) reason = "本机环境已通过全面测试。导出前将再次核对源码和环境。";
  $("#reason").textContent = reason;
  $("#before-export").hidden = !local || testing || state.canExport;
  $("#export-form").hidden = !local || testing || !state.canExport;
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
  tests.controls(Boolean(unavailable || state.kind === "invalid"));
  for (const field of all("#files, #offline, #import-form input, #name")) field.disabled = Boolean(unavailable);
  if (trigger) {
    trigger.toggleAttribute("data-progress", Boolean(pending || running()));
    if (!pending && !running() && !retryRequest) trigger = null;
  }
  if (unavailable) return;
  $("[data-action=build]").disabled = !ready();
  $("[data-action=full]").disabled = !ready();
  $("#export-form button").disabled = state.kind !== "local" || !state.canExport;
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
  renderExport();
  tests.render();
  $("#activity").hidden = !job;
  $("#status").disabled = !job;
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
  log.hidden = false;
  const text = job.log || (running() ? "操作已受理，等待输出…" : "退出码 " + job.code);
  if (log.textContent !== text) {
    log.textContent = text;
    if (follow) log.scrollTop = log.scrollHeight;
  }
  $("[data-copy=log]").disabled = !job.log;
}

function showProblem(message, request) {
  $("#status").disabled = false;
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
$("#cancel").onclick = () => dialog.close();
$("#confirm").onclick = () => {
  dialog.close();
  submit($("[data-action=clean]"), "clean", {confirmed: true});
};
for (const button of all("[data-action]")) {
  button.onclick = () => {
    const action = button.dataset.action;
    if (action === "clean") return dialog.showModal();
    const options = {};
    if (action === "prepare") options.offline = $("#offline").checked;
    if (action === "full") tests.options(options);
    submit(button, action, options);
  };
}

$("#files").onchange = event => {
  if (event.target.value) $("#archive").value = event.target.value;
  event.target.value = "";
};
$("#import-form [name=sha256]").oninput = event => {
  $("#checksum-state").textContent = event.target.value.trim() ? "（已填写）" : "（可选）";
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
