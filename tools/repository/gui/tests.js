"use strict";

// One catalog comes from the CLI. Local selection only previews prerequisites.
// The CLI constructs the actual plan, including on a retry.
function setupTests() {
  const suite = $("#test-form select");
  const jobs = $("#test-jobs");
  const groups = $("#test-groups");
  const stop = $("#stop-tests");
  const retry = $("#retry-tests");
  const results = $("#test-results");
  const catalog = new Map();
  const statuses = {
    waiting: ["等待", ""], running: ["执行中", "busy"], passed: ["通过", "positive"],
    failed: ["失败", "error"], blocked: ["前置未满足", "stopped"], stopped: ["已停止", "stopped"]
  };
  const selected = () => Array.from(all("input:checked", groups), input => input.value);
  const failed = () => job.modules.filter(row => ["failed", "blocked"].includes(row.status));
  const unfinished = row => ["waiting", "running"].includes(row.status);

  function load(items) {
    const sections = new Map();
    for (const item of items) {
      catalog.set(item.id, item);
      if (!sections.has(item.group)) {
        const section = document.createElement("details");
        section.append(document.createElement("summary"), document.createElement("div"));
        groups.append(section);
        sections.set(item.group, section);
      }
      const label = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = item.id;
      const text = document.createElement("span");
      const name = document.createElement("strong");
      const detail = document.createElement("span");
      name.textContent = item.label;
      detail.className = "note";
      detail.textContent = item.description;
      text.append(name, detail);
      if (item.assets.length) {
        const note = document.createElement("span");
        note.className = "note";
        note.textContent = "需要 " + item.assets.map(key => components[key] || key).join("、");
        text.append(note);
      }
      label.append(checkbox, text);
      $("div", sections.get(item.group)).append(label);
    }
    selection();
  }

  function selection() {
    const ids = selected();
    const covered = new Set(ids.flatMap(id => catalog.get(id).covers));
    const automatic = new Set();
    function addRequirements(id) {
      for (const required of catalog.get(id).requires) {
        if (!ids.includes(required) && !automatic.has(required)) {
          automatic.add(required);
          addRequirements(required);
        }
      }
    }
    for (const id of ids) if (!covered.has(id)) addRequirements(id);
    const names = items => items.map(id => catalog.get(id).label).join("、");
    $("#selection").textContent = ids.length ? "已选 " + ids.length + " 项 · " + names(ids) : "展开分组，选择一个或多个模块。";
    const included = ids.filter(id => covered.has(id));
    $("#requires").textContent = [
      automatic.size && "自动加入前置步骤 · " + names([...automatic]),
      included.length && "已被其他测试覆盖，无需重复运行 · " + names(included)
    ].filter(Boolean).join("。");
    for (const section of groups.children) {
      const inputs = all("input", section);
      const count = all("input:checked", section).length;
      $("summary", section).textContent = catalog.get(inputs[0].value).group +
        (count ? " · 已选 " + count + " / " : " · ") + inputs.length;
    }
  }

  groups.onchange = () => {
    selection();
    setControls();
  };
  $("#clear-tests").onclick = () => {
    for (const checkbox of all("input", groups)) checkbox.checked = false;
    groups.onchange();
    suite.focus();
  };
  suite.onchange = () => setControls();

  function options(values) {
    if (["check", "rust"].includes(values.suite)) return;
    if (values.suite === "only" && !values.modules) values.modules = selected();
    if (jobs.value) values.jobs = Number(jobs.value);
  }

  function controls(disabled) {
    const only = suite.value === "only";
    const busy = Boolean(pending || running() || retryRequest);
    $("#filter").hidden = suite.value !== "rust";
    $("#filter").disabled = busy || $("#filter").hidden;
    $("#test-picker").hidden = !only;
    $("#test-form [type=submit]").disabled = disabled || (only && !selected().length);
    $("#clear-tests").disabled = busy || !selected().length;
    suite.disabled = jobs.disabled = busy;
    for (const checkbox of all("input", groups)) checkbox.disabled = busy;
    stop.disabled = Boolean(pending || retryRequest || job?.stopping || !running() ||
                            !job.modules?.some(unfinished));
    stop.toggleAttribute("data-progress", pending?.action === "stop");
    retry.disabled = disabled;
  }

  stop.onclick = () => update("run", {action: "stop", id: job.id});
  retry.onclick = () => {
    // Use the visible job’s failed IDs even if another terminal has run more tests.
    const values = {suite: "only", modules: failed().map(row => row.id)};
    options(values);
    submit(retry, "test", values);
  };

  function renderRow(row, result) {
    badge($(".badge", row), ...statuses[result.status]);
    $(".test-time", row).textContent = result.status === "waiting" ? "—" : result.seconds.toFixed(1) + " 秒";
    if (!row.open) return;
    const last = result.lastOutput && new Date(result.lastOutput * 1000).toLocaleTimeString("zh-CN");
    const code = result.code != null ? "退出码 " + result.code : "";
    $(".test-reason", row).textContent = result.reason;
    $(".test-output", row).textContent = [code, last ? "最近输出 " + last : "暂无输出",
      result.truncated && "仅保留末尾日志"].filter(Boolean).join(" · ");
    const log = $("pre", row);
    if (log.textContent !== result.log) {
      const follow = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
      log.textContent = result.log;
      if (follow) log.scrollTop = log.scrollHeight;
    }
    $("button", row).disabled = !result.log;
  }

  function testHint(items, errors) {
    if (running() && job.stopping) return "已收到停止请求，不再启动新模块，正在等待已启动的模块收尾。";
    if (running() && items.some(unfinished)) {
      return "展开模块查看日志。停止后不再启动新模块，已启动的模块会运行至结束。";
    }
    if (running()) return items.length ? "模块已结束，正在汇总结果。" : "正在准备测试模块和所需材料。";
    if (job.status === "stopped") return "测试已停止，可重新运行测试。";
    if (errors) return "局部重试只运行失败、受阻的模块及其前置步骤。";
    if (job.status === "failed") return items.length ? "测试未通过，请查看总日志。" : "未能启动测试模块，请查看总日志。";
    return "展开模块查看结果与日志。";
  }

  function render() {
    const items = job?.modules;
    $("#test-progress").hidden = !items;
    if (results.dataset.job !== job?.id) {
      results.replaceChildren();
      results.dataset.job = job?.id || "";
    }
    if (!items) return;

    const passed = items.filter(row => row.status === "passed").length;
    const errors = failed().length;
    const done = items.filter(row => !unfinished(row)).length;
    const meter = $("#test-meter");
    meter.hidden = !items.length;
    meter.max = items.length || 1;
    meter.value = done;
    stop.hidden = !running();
    retry.hidden = running() || !errors;
    $("#test-summary").textContent = items.length ?
      ["已结束模块 " + done + " / " + items.length, "通过 " + passed, errors && "失败或受阻 " + errors]
        .filter(Boolean).join(" · ") : running() ? "正在准备测试" : "未启动测试模块";
    const hint = $("#test-hint");
    const message = testHint(items, errors);
    hint.classList.toggle("error", job.status === "failed" && !errors);
    if (hint.textContent !== message) hint.textContent = message;

    // Rows stay in plan order. A poll must never replace an open panel or its focused controls.
    items.forEach((result, index) => {
      let row = results.children[index];
      if (!row) {
        row = $("#test-row").content.firstElementChild.cloneNode(true);
        row.dataset.module = result.id;
        $(".test-label", row).textContent = result.label;
        $("pre", row).setAttribute("aria-label", result.label + "日志");
        $("button", row).onclick = () => copyText($("pre", row).textContent, "已复制模块日志");
        row.ontoggle = () => {
          if (row.isConnected && row.open) renderRow(row, job.modules[index]);
        };
        results.append(row);
      }
      renderRow(row, result);
    });
  }

  return {controls, load, options, render};
}
