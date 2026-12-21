"use strict";

// The server owns the latest job, including across reloads.
const $ = (selector, root = document) => root.querySelector(selector);
const all = (selector, root = document) => root.querySelectorAll(selector);
const labels = {
  doctor: "检查工具版本", fetch: "下载 Cargo 依赖", models: "下载全部模型", "verify-models": "校验模型",
  full: "全面测试", test: "局部测试", build: "构建项目", clean: "清理中间文件",
  exit: "退出", refresh: "刷新", stop: "停止测试"
};
const components = {
  rust: "Rust", cargo: "Cargo", node: "Node.js", playwright: "Playwright",
  browser: "Chromium", faces: "人脸模型", clip: "图文模型", ffmpeg: "FFmpeg",
  speech: "语音工具与模型", rclone: "备份助手", fixtures: "真实样本"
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
window.onpopstate = () => navigate(history.state?.page || "build");

function badge(element, text, tone = "") {
  element.textContent = text;
  element.className = "badge " + tone;
}

function renderState(next) {
  const first = !state;
  state = next;
  const windows = state.program.endsWith(".exe");
  if (first) {
    tests.load(state.catalog);
    const initial = Array.from(all("nav button"), button => button.dataset.page).includes(history.state?.page)
      ? history.state.page : "build";
    history.replaceState({page: initial}, "");
    navigate(initial, false);
  }

  $("#root").textContent = state.root;
  $("#platform").textContent = state.platform;
  $("#version").textContent = "v" + state.version;
  $("#program").textContent = state.program;
  $("#command").textContent = windows ? ".\\dist\\cloud-drive.exe" : "./dist/cloud-drive";
  $("#warning").textContent = state.warning;
  $("#warning").hidden = !state.warning;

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
  $("#with-tools").disabled = Boolean(unavailable);
  tests.controls(Boolean(unavailable));
  if (trigger) {
    trigger.toggleAttribute("data-progress", Boolean(pending || running()));
    if (!pending && !running() && !retryRequest) trigger = null;
  }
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
  if (job?.action === "build" && running()) badge($("#built"), "正在构建", "busy");
  else if (state.warning) badge($("#built"), "状态待确认", "stopped");
  else badge($("#built"), state.built ? "已有程序" : "尚未构建", state.built ? "positive" : "");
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
  update("run", {id: crypto.randomUUID(), action, ...options});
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
    if (action === "full") tests.options(options);
    if ((action === "models" || action === "verify-models") && $("#with-tools").checked) {
      options.withTools = true;
    }
    submit(button, action, options);
  };
}

$("#test-form").onsubmit = event => {
  event.preventDefault();
  const options = Object.fromEntries(new FormData(event.currentTarget));
  if (options.filter) options.filter = options.filter.trim();
  tests.options(options);
  submit($("#test-form button[type=submit]"), "test", options);
};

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
