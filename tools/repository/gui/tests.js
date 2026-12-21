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
    retry.disabled = disabled || job?.active !== state?.active;
  }

  stop.onclick = () => update("run", {action: "stop", id: job.id});
  retry.onclick = () => {
    // A different terminal may have replaced the latest report since this run.
    const values = {suite: "only", modules: failed().map(row => row.id), active: job.active};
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

  function fullInfo() {
    if (running() && job.action !== "full") return "正在" + labels[job.action] + "，请等操作结束后再运行全面测试。";
    if (!ready()) return "请先获取环境。";
    const scope = "重新编译，保留 dist 中的程序。全部模块、读取审计和材料复核都需通过。";
    if (state.kind === "imported") return scope + "导入的环境包可以复测，不能再次导出。";
    return scope + (state.canExport && !running() ? "重新测试将使原来的通过记录失效。" : "通过后可导出本机环境。");
  }

  // Phase messages are hints. Only the final job status can confirm success.
  function fullHint(allPassed) {
    const log = job.log;
    if (job.status === "success") return "全部模块、读取审计和材料复核均已通过。";
    if (job.status === "stopped") return "全面测试已停止，可重新运行全面测试。";
    const reviewing = /^正在复核测试使用的全部材料和源码/m.test(log);
    if (job.status === "failed") {
      if (reviewing) return "全面测试在材料复核或保存结果时失败，请查看总日志。";
      // A previous failure may also appear in the history printed during preflight.
      if (/^(?:操作未完成，)?读取审计未通过/m.test(log)) return "读取审计未通过，请查看总日志，处理后重新运行全面测试。";
      return allPassed ? "模块已通过，全面测试未通过。请查看总日志。" : "未能启动测试模块，请查看总日志。";
    }
    if (reviewing) return "读取审计已通过，正在复核环境材料和源码。";
    if (/^正在核对读取审计证据/m.test(log)) return "正在核对读取审计证据，完成材料复核后才能确认结果。";
    if (allPassed) return "模块已通过，正在核对读取审计结果和环境材料。";
    if (/^正在校验和准备 /m.test(log)) return "正在审计依赖来源并准备测试材料。";
    return /^正在启动读取审计/m.test(log) ? "正在启动读取审计。" : "正在检查环境与测试材料。";
  }

  function testHint(items, errors, passed) {
    if (running() && job.stopping) return "已收到停止请求，不再启动新模块，正在等待已启动的模块收尾。";
    if (running() && items.some(unfinished)) {
      return (job.action === "full" ? "正在运行测试并审计依赖读取。" : "") +
        "展开模块查看日志。停止后不再启动新模块，已启动的模块会运行至结束。";
    }
    if (!running() && errors) return job.active === state.active
      ? "仅重试失败、受阻的模块及其前置步骤。局部重试不授予完整环境导出资格。"
      : "环境已变化，请在全面测试页重新选择模块。";
    if (job.action === "full") return fullHint(items.length && passed === items.length);
    if (running()) return items.length ? "模块已结束，正在汇总结果。" : "正在检查环境与测试材料。";
    return items.length ? "展开模块查看结果与日志。" : "请查看下方总日志。";
  }

  function render() {
    const info = fullInfo();
    if ($("#full-info").textContent !== info) $("#full-info").textContent = info;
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
    const message = testHint(items, errors, passed);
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
