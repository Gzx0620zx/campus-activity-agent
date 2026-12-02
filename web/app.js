"use strict";

const $ = (selector) => document.querySelector(selector);

const form = $("#activity-form");
const fields = $("#form-fields");
const submitButton = $("#submit-button");

let config;
let stages = [];
let jobId = null;
let cursor = 0;
let startedAt = null;

let currentResult = null;
let busy = false;
let elapsedTimer;
let pollTimer;
let logCount = 0;

const stageStates = new Map();
const SESSION_KEY = "campus-active-job";


/* 创建页面元素 */
function element(tag, className, value) {
  const node = document.createElement(tag);

  if (className) {
    node.className = className;
  }

  if (value !== undefined) {
    node.textContent = String(value);
  }

  return node;
}


/* 显示或清除错误提示 */
function showError(message) {
  const errorBox = $("#form-error");

  errorBox.textContent = message;
  errorBox.hidden = !message;
}
function syncHeadcount() {
  const counts = [];
  let valid = true;

  for (const [name, label] of [
    ["expected_participants", "观众／活动参与者人数"],
    ["staff_count", "工作人员人数"],
  ]) {
    const field = form.elements[name];
    const raw = field.value;

    const ok =
      /^[0-9]{1,6}$/.test(raw) &&
      Number(raw) >= 1;

    field.setCustomValidity(
      ok
        ? ""
        : label + "须填写1至999999的整数，只填数字，不带单位。"
    );

    valid = valid && ok;
    counts.push(Number(raw));
  }

  $("#headcount-preview").textContent = valid
    ? (
        "现场总人数：" + (counts[0] + counts[1]) + "人"
        + "（观众／活动参与者" + counts[0]
        + "人＋工作人员" + counts[1] + "人）"
      )
    : "观众和工作人员均须填写1至999999的整数，不能为0。";

  return valid;
}

form.elements.expected_participants.addEventListener(
  "input", syncHeadcount
);

form.elements.staff_count.addEventListener(
  "input", syncHeadcount
);

syncHeadcount();

function syncTimeFlex() {
  const enabled = form.elements.allow_time_flex.checked;
  const extraInput = form.elements.time_flex_minutes;

  $("#time-flex-options").hidden = !enabled;

  extraInput.disabled = !enabled || busy;
  extraInput.required = enabled;

  const base = Number(
    form.elements.duration_minutes.value
  );

  const extra = enabled
    ? Number(extraInput.value)
    : 0;

  const validBase =
    Number.isInteger(base) &&
    base >= 1 &&
    base <= 999999;

  const validExtra =
    !enabled ||
    (
      Number.isInteger(extra) &&
      extra >= 1 &&
      extra <= 999999
    );

  $("#time-limit-preview").textContent =
    validBase && validExtra
      ? (
          "本次可接受的最长时间：" +
          (base + extra) + "分钟" +
          (
            enabled
              ? "（原定" + base + "分钟＋浮动" + extra + "分钟）"
              : "（不允许超时）"
          )
        )
      : "请填写有效的活动时间和浮动分钟数。";
}

form.elements.allow_time_flex.addEventListener(
  "change",
  () => {
    if (
      form.elements.allow_time_flex.checked &&
      !form.elements.time_flex_minutes.value
    ) {
      form.elements.time_flex_minutes.value = "10";
    }

    syncTimeFlex();
  }
);

form.elements.time_flex_minutes.addEventListener(
  "input", syncTimeFlex
);

form.elements.duration_minutes.addEventListener(
  "input", syncTimeFlex
);

/* 控制运行期间的表单状态 */
function setBusy(value) {
  busy = value;

  fields.disabled = value;
  $("#example-button").disabled = value;

  submitButton.firstElementChild.textContent = value
    ? "正在打磨你的活动方案…"
    : "开始生成活动方案";

  $("#status-dot").className = value
    ? "status-dot running"
    : "status-dot";
    syncTimeFlex();
}


/* 绘制真实步骤状态 */
function drawStages() {
  const root = $("#steps");
  root.replaceChildren();

  const stateNames = {
    waiting: "等待中",
    active: "进行中",
    done: "已完成",
    failed: "未完成",
    skipped: "无需执行",
    blocked: "未执行",
  };

  stages.forEach((stage, index) => {
    const state = stageStates.get(stage.name) || "waiting";

    const item = element("li", "step " + state);

    let markerText = String(index + 1).padStart(2, "0");

    if (state === "done") {
      markerText = "✓";
    } else if (state === "failed") {
      markerText = "!";
    }

    const marker = element(
      "span",
      "step-marker",
      markerText
    );

    const body = element("div");
    const heading = element("div", "step-heading");
    const title = element("div");

    title.append(
      element("span", "step-title", stage.label),
      element("span", "step-agent", stage.agent)
    );

    heading.append(
      title,
      element(
        "span",
        "step-state",
        stateNames[state] || "等待中"
      )
    );

    const description = state === "skipped"
      ? "初审已通过，这一步无需执行"
      : stage.hint;

    body.append(
      heading,
      element("p", "step-description", description)
    );

    item.append(marker, body);

    if (state === "active") {
      item.setAttribute("aria-current", "step");
    }

    root.append(item);
  });
}


/* 更新运行时长 */
function elapsed() {
  if (!startedAt) return;

  const seconds = Math.max(
    0,
    Math.floor((Date.now() - startedAt) / 1000)
  );

  const minutes = Math.floor(seconds / 60);
  const remainingSeconds = String(
    seconds % 60
  ).padStart(2, "0");

  $("#elapsed").textContent =
    "已用时 " + minutes + "分" + remainingSeconds + "秒";
}


/* 添加运行记录 */
function addLog(time, message) {
  const root = $("#log-body");

  if (!logCount) {
    root.replaceChildren();
  }

  const row = element("p");

  row.append(
    element("time", "", time || ""),
    document.createTextNode(String(message || ""))
  );

  root.append(row);

  logCount += 1;
  $("#log-count").textContent = String(logCount);

  // 页面最多保留500条记录，避免长时间运行导致页面变慢。
  while (root.children.length > 500) {
    root.firstChild.remove();
  }

  root.scrollTop = root.scrollHeight;
}


/* 处理服务端传回的步骤事件 */
function applyEvent(event) {
  if (event.type === "stage_started") {
    stageStates.set(event.stage, "active");

    const stage = stages.find(
      (item) => item.name === event.stage
    );

    const label = stage ? stage.label : event.stage;

    $("#live-label").textContent = label + " · 进行中";

    addLog(event.time, "开始：" + label);

  } else if (event.type === "stage_completed") {
    stageStates.set(event.stage, "done");

    addLog(event.time, "完成：" + event.stage);

  } else if (event.type === "log") {
    addLog(event.time, event.message);

  } else if (event.type === "failed") {
    addLog(event.time, event.message);

  } else if (event.type === "finished") {
    $("#live-label").textContent =
      "正在整理完整文字结果…";
  }
}


/* 仅允许普通网页链接 */
function safeLink(url) {
  try {
    const parsed = new URL(url);

    if (["https:", "http:"].includes(parsed.protocol)) {
      return parsed.href;
    }
  } catch (_) {
    // 无效地址作为普通文字处理。
  }

  return null;
}


/* 解析少量行内Markdown，不执行原始HTML */
function inline(node, text) {
  const content = String(text || "");

  const tokens =
    /\*\*([^*]+)\*\*|\[([^\]]+)\]\(([^)]+)\)/g;

  let offset = 0;

  for (const match of content.matchAll(tokens)) {
    node.append(
      document.createTextNode(
        content.slice(offset, match.index)
      )
    );

    if (match[1]) {
      node.append(
        element("strong", "", match[1])
      );

    } else {
      const url = safeLink(match[3]);

      if (url) {
        const link = element("a", "", match[2]);

        link.href = url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";

        node.append(link);

      } else {
        node.append(
          document.createTextNode(match[2])
        );
      }
    }

    offset = match.index + match[0].length;
  }

  node.append(
    document.createTextNode(
      content.slice(offset)
    )
  );
}


/* 将方案Markdown显示为标题、列表和表格 */
function renderMarkdown(text, target) {
  const lines = String(text || "")
    .replace(/\r\n/g, "\n")
    .split("\n");

  let list = null;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();

    if (!line) {
      list = null;
      continue;
    }

    const isTable =
      line.startsWith("|") &&
      i + 1 < lines.length &&
      /^\|[\s:|\-]+\|$/.test(
        lines[i + 1].trim()
      );

    if (isTable) {
      const wrap = element("div", "table-wrap");
      const table = element("table");
      const head = element("thead");
      const body = element("tbody");

      const cells = (value) => {
        return value
          .trim()
          .replace(/^\||\|$/g, "")
          .split("|")
          .map((cell) => cell.trim());
      };

      const headerRow = element("tr");

      cells(line).forEach((value) => {
        const th = element("th");
        th.scope = "col";

        inline(th, value);
        headerRow.append(th);
      });

      head.append(headerRow);

      // 跳过表头和分隔线。
      i += 2;

      while (
        i < lines.length &&
        lines[i].trim().startsWith("|")
      ) {
        const row = element("tr");

        cells(lines[i]).forEach((value) => {
          const td = element("td");

          inline(td, value);
          row.append(td);
        });

        body.append(row);
        i += 1;
      }

      i -= 1;

      table.append(head, body);
      wrap.append(table);
      target.append(wrap);

      list = null;
      continue;
    }

    const heading = line.match(
      /^(#{1,6})\s+(.+)$/
    );

    if (heading) {
      const headingLevel = Math.min(
        heading[1].length,
        3
      );

      const node = element("h" + headingLevel);

      inline(node, heading[2]);
      target.append(node);

      list = null;
      continue;
    }

    const bullet = line.match(
      /^([-*]|\d+[.、])\s+(.+)$/
    );

    if (bullet) {
      const kind = /^\d/.test(bullet[1])
        ? "OL"
        : "UL";

      if (!list || list.tagName !== kind) {
        list = element(kind.toLowerCase());
        target.append(list);
      }

      const item = element("li");

      inline(item, bullet[2]);
      list.append(item);

      continue;
    }

    list = null;

    const paragraph = element("p");

    inline(paragraph, line);
    target.append(paragraph);
  }
}


/* 切换结果标签 */
function selectTab(tab) {
  if (!currentResult) return;

  const target = $("#result-document");
  target.replaceChildren();

  document.querySelectorAll("[data-tab]").forEach(
    (button) => {
      const selected = button.dataset.tab === tab;

      button.setAttribute(
        "aria-selected",
        String(selected)
      );

      button.tabIndex = selected ? 0 : -1;
    }
  );

  target.setAttribute(
    "aria-labelledby",
    "tab-" + tab
  );

  if (tab === "plan") {
    renderMarkdown(
      currentResult.plan_text,
      target
    );
  }

  if (tab === "review") {
    const report = String(
      currentResult.report || ""
    );

    const start = report.indexOf(
      "五、最终评估意见"
    );

    const end = report.indexOf(
      "六、参考资料",
      start
    );

    const reviewText = start >= 0
      ? report.slice(
          start,
          end >= 0 ? end : undefined
        ).trim()
      : report;

    target.append(
      element("pre", "", reviewText)
    );

    if (currentResult.revision_notes) {
      target.append(
        element(
          "h2",
          "",
          "策划 Agent 的修改说明"
        ),
        element(
          "p",
          "issue-notice",
          "以下为修改自述，问题是否解决以最终评估为准。"
        )
      );

      renderMarkdown(
        currentResult.revision_notes,
        target
      );
    }
  }

  if (tab === "sources") {
    target.append(
      element("h2", "", "本次策划参考建议")
    );

    renderMarkdown(
      currentResult.research_advice ||
      "本轮没有单独保存参考建议。",
      target
    );

    target.append(
      element("h2", "", "原文来源")
    );

    const sources = Array.isArray(
      currentResult.sources
    )
      ? currentResult.sources
      : [];

    sources.forEach((source) => {
      const box = element("div", "source");

      box.append(
        element(
          "strong",
          "",
          "[" + source.reference + "] " + source.title
        )
      );

      const url = safeLink(source.url);

      if (url) {
        const link = element(
          "a",
          "",
          source.url
        );

        link.href = url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";

        box.append(link);
      }

      target.append(box);
    });
  }
}


/* 显示最终方案及真实评估结论 */
function displayResult(result) {
  currentResult = result;

  $("#result-empty").hidden = true;
  $("#result-content").hidden = false;
  $("#download-button").disabled = false;

  const mapping = {
    PASS: [
      "本轮审查通过",
      "方案已完成本轮检查。场地、设备与审批仍需组织者确认。",
      "",
    ],

    REVISE: [
      "方案已生成，仍有问题需要处理",
      "已完成一次修改和复查，仍有待处理事项。请查看“结论与评估”，本轮不会继续自动修改。",
      "warning",
    ],

    INCOMPLETE: [
      "草案已生成，审查尚未完成",
      "本次未完成有效审查，请阅读评估说明，不能将草案视为已通过。",
      "error",
    ],
  };

  const [title, description, style] =
    mapping[result.decision] || [
      "结论待确认",
      "请检查本次记录。",
      "error",
    ];

  $("#verdict-title").textContent = title;
  $("#verdict-description").textContent = description;

  $("#verdict-banner").className =
    "verdict-banner " + style;

  $("#version-badge").textContent =
    "方案 V" + result.version;

  $("#result-title").textContent =
    "你的活动策划草案";

    const timeSummary = String(
    result.time_summary || ""
  ).trim();

  $("#time-summary").textContent = timeSummary;
  $("#time-summary").hidden = !timeSummary;

  const advice = String(
    result.optional_advice || ""
  ).trim().replace(/\*\*/g, "");

  $("#optional-advice").textContent = advice
    ? "完善建议与待确认事项：\n" + advice
    : "";

  $("#optional-advice").hidden = !advice;

  if (result.decision === "PASS" && advice) {
    $("#verdict-title").textContent =
      "本轮审查通过 · 附完善建议";
  }
  selectTab("plan");
}


/* 本轮任务结束 */
function finish(data) {
  clearTimeout(pollTimer);
  clearInterval(elapsedTimer);

  elapsed();
  setBusy(false);

  try {
    sessionStorage.removeItem(SESSION_KEY);
  } catch (_) {
    // 浏览器存储不可用时，不影响结果展示。
  }

  $("#status-dot").className =
    "status-dot " +
    (data.status === "failed" ? "failed" : "completed");

  stages.forEach((stage) => {
    if (stageStates.get(stage.name) === "active") {
      stageStates.set(
        stage.name,
        data.status === "failed" ? "failed" : "done"
      );
    }

    if (!stageStates.has(stage.name)) {
      const skipped =
        data.status === "completed" &&
        data.result?.decision === "PASS";

      stageStates.set(
        stage.name,
        skipped ? "skipped" : "blocked"
      );
    }
  });

  if (data.status === "failed") {
    $("#live-label").textContent =
      "本轮已停止，请查看记录";

    showError(
      data.error ||
      "本次流程未完成，请查看运行记录。"
    );

    $("#result-empty").replaceChildren(
      element(
        "h3",
        "",
        "本轮未能完成策划"
      ),
      element(
        "p",
        "",
        data.error || "请检查运行记录后重试。"
      )
    );

  } else {
    displayResult(data.result);

    $("#live-label").textContent =
      data.result.decision === "PASS"
        ? "已完成 · 本轮审查通过"
        : "已结束 · 请查看评估意见";

    $("#result-section").scrollIntoView({
      behavior: "smooth",
      block: "start",
    });
  }

  drawStages();
}


/* 持续读取服务端进度 */
async function poll() {
  if (!jobId) return;

  try {
    const url =
      "/api/job?id=" +
      encodeURIComponent(jobId) +
      "&after=" +
      cursor;

    const response = await fetch(url, {
      headers: {
        "X-Campus-Token": config.token,
      },
      cache: "no-store",
    });

    const data = await response.json();

    if (!response.ok) {
      if ([403, 404].includes(response.status)) {
        finish({
          status: "failed",
          error: data.error,
        });

        return;
      }

      throw new Error(
        data.error || "暂时无法读取进度"
      );
    }

    data.events.forEach(applyEvent);
    cursor = data.cursor;

    data.completed_stages.forEach((stage) => {
      stageStates.set(stage, "done");
    });

    if (
      data.current_stage &&
      !data.completed_stages.includes(
        data.current_stage
      )
    ) {
      stageStates.set(
        data.current_stage,
        "active"
      );
    }

    drawStages();

    if (
      data.status !== "running" &&
      !data.has_more
    ) {
      finish(data);
      return;
    }

    pollTimer = setTimeout(
      poll,
      data.has_more ? 60 : 1000
    );

  } catch (_) {
    $("#live-label").textContent =
      "连接暂时中断，正在重连…";

    pollTimer = setTimeout(poll, 2500);
  }
}


/* 开始跟踪指定任务，或恢复刷新前的任务 */
function startWatching(id, startTime) {
  clearTimeout(pollTimer);
  clearInterval(elapsedTimer);

  jobId = id;
  cursor = 0;
  startedAt = startTime;

  stageStates.clear();

  logCount = 0;
  $("#log-count").textContent = "0";

  $("#log-body").replaceChildren(
    element(
      "p",
      "log-empty",
      "正在连接本次运行…"
    )
  );

  currentResult = null;

  $("#download-button").disabled = true;
  $("#result-content").hidden = true;
  $("#result-empty").hidden = false;

  $("#result-title").textContent =
    "方案，在这里成形";

  $("#result-empty").replaceChildren(
    element(
      "span",
      "empty-symbol",
      "✳"
    ),
    element(
      "h3",
      "",
      "正在为你整理活动方案"
    ),
    element(
      "p",
      "",
      "处理进度会实时更新。你可以展开运行记录查看具体处理情况。"
    )
  );

  setBusy(true);
  drawStages();
  showError("");

  $("#live-label").textContent =
    "需求已提交，正在启动…";

  elapsed();
  elapsedTimer = setInterval(elapsed, 1000);

  try {
    sessionStorage.setItem(
      SESSION_KEY,
      JSON.stringify({
        id,
        startedAt,
      })
    );
  } catch (_) {
    // 只保存任务编号及开始时间，不保存活动表单。
  }

  poll();
}


/* 提交活动需求 */
form.addEventListener("submit", async (event) => {
  event.preventDefault();

  if (busy || !config) return;

  showError("");
  if (!syncHeadcount() || !form.reportValidity()) return;
  const input = new FormData(form);

  // 网页只提交活动需求。
  const data = {
    target_unit: String(
      input.get("target_unit") || ""
    ).trim(),

    activity_theme: String(
      input.get("activity_theme") || ""
    ).trim(),

    activity_goal: String(
      input.get("activity_goal") || ""
    ).trim(),

    expected_participants: Number(
      input.get("expected_participants")
    ),
    staff_count:
      String(input.get("staff_count") ?? "").trim() === ""
        ? null
        : Number(input.get("staff_count")),
    duration_minutes: Number(
      input.get("duration_minutes")
    ),
          allow_time_flex:
      form.elements.allow_time_flex.checked,

    time_flex_minutes:
      form.elements.allow_time_flex.checked
        ? Number(input.get("time_flex_minutes"))
        : 0,

    venue: String(
      input.get("venue") || ""
    ).trim(),

    restrictions: String(
      input.get("restrictions") || ""
    ).trim(),

    search_keywords: String(
      input.get("search_keywords") || ""
    ).trim(),

    is_fictional_requirement:
      form.elements.is_fictional_requirement.checked,
  };

  setBusy(true);

  try {
    const response = await fetch("/api/jobs", {
      method: "POST",

      headers: {
        "Content-Type": "application/json",
        "X-Campus-Token": config.token,
      },

      body: JSON.stringify(data),
    });

    const result = await response.json();

    if (!response.ok) {
      throw new Error(
        result.error || "提交失败，请重试。"
      );
    }

    startWatching(result.id, Date.now());

  } catch (error) {
    setBusy(false);

    showError(
      error.message ||
      "未能连接服务，请确认启动终端保持开启。"
    );
  }
});


/* 填入音乐节模拟示例 */
$("#example-button").addEventListener("click", () => {
  const example = {
    target_unit: "计算机学院",

    activity_theme: "草坪音乐节",

    activity_goal:
      "丰富同学课余生活，为同学提供音乐才艺展示和互动交流的机会，兼顾观众参与感。",

    expected_participants: 120,
    staff_count: 10,
    duration_minutes: 120,

    venue:
      "操场，具体位置和使用许可待确认",

    restrictions:
      "设备与物资优先校内借用；日期、人员和审批尚未确定。",

    search_keywords:
      "音乐节,草坪音乐节",
  };

  Object.entries(example).forEach(([key, value]) => {
    form.elements[key].value = value;
  });

  form.elements.is_fictional_requirement.checked = true;
    form.elements.allow_time_flex.checked = false;
  form.elements.time_flex_minutes.value = "10";
  syncTimeFlex();
    syncHeadcount();
});


/* 结果标签：鼠标点击与键盘切换 */
document.querySelectorAll("[data-tab]").forEach(
  (button) => {
    button.addEventListener("click", () => {
      selectTab(button.dataset.tab);
    });

    button.addEventListener("keydown", (event) => {
      const supportedKeys = [
        "ArrowLeft",
        "ArrowRight",
        "Home",
        "End",
      ];

      if (!supportedKeys.includes(event.key)) {
        return;
      }

      event.preventDefault();

      const buttons = Array.from(
        document.querySelectorAll("[data-tab]")
      );

      let index = buttons.indexOf(button);

      if (event.key === "Home") {
        index = 0;

      } else if (event.key === "End") {
        index = buttons.length - 1;

      } else {
        const direction =
          event.key === "ArrowRight" ? 1 : -1;

        index =
          (index + direction + buttons.length) %
          buttons.length;
      }

      buttons[index].focus();
      selectTab(buttons[index].dataset.tab);
    });
  }
);


/* 下载完整文字报告 */
$("#download-button").addEventListener("click", () => {
  if (!currentResult) return;

  const blob = new Blob(
    [
      "\uFEFF",
      currentResult.report,
    ],
    {
      type: "text/plain;charset=utf-8",
    }
  );

  const url = URL.createObjectURL(blob);
  const link = element("a");

  link.href = url;
  link.download = "聊大活动策划结果.txt";

  document.body.append(link);
  link.click();
  link.remove();

  setTimeout(() => {
    URL.revokeObjectURL(url);
  }, 1000);
});


/* 初始化页面，只读取令牌与步骤定义 */
async function initialize() {
  submitButton.disabled = true;

  try {
    const response = await fetch("/api/config", {
      cache: "no-store",
    });

    if (!response.ok) {
      throw new Error("工作台连接失败");
    }

    config = await response.json();

    if (
      !config.token ||
      !Array.isArray(config.stages)
    ) {
      throw new Error("工作台初始化失败");
    }

    stages = config.stages;

    drawStages();
    submitButton.disabled = false;
        syncTimeFlex();

    let saved;

    try {
      saved = JSON.parse(
        sessionStorage.getItem(SESSION_KEY)
      );
    } catch (_) {
      // 无有效历史任务时，直接使用新表单。
    }

    if (
      saved?.id &&
      Number.isFinite(saved.startedAt)
    ) {
      startWatching(
        saved.id,
        saved.startedAt
      );
    }

  } catch (_) {
    showError(
      "工作台暂时无法连接，请保持启动终端开启后刷新页面。"
    );
  }
}


initialize();