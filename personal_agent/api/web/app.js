import { icon, draw } from "./art.js";
draw();
const $ = (id) => document.getElementById(id);
const esc = (x) =>
  String(x ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const date = (t) =>
  t
    ? new Date(t * 1000).toLocaleString("zh-CN", {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "待安排";
const local = (t) => {
  let d = new Date(t * 1000);
  return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
let session = sessionStorage.studySession || "main",
  goal = sessionStorage.studyGoal || null;
let data,
  recents = [],
  rows = [],
  page = "chat",
  controller,
  toastTimer,
  refreshTimer,
  revision = 0,
  historyVersion = 0;
const pages = {
  goals: ["Goals", "target"],
  schedules: ["固定计划", "calendar"],
  permissions: ["来源权限", "shield"],
  inbox: ["收件箱", "inbox"],
};
const state = {
  active: "进行中",
  paused: "已暂停",
  cancelled: "已取消",
  done: "已完成",
  queued: "排队中",
  running: "执行中",
  retry: "等待重试",
  waiting_input: "等待答复",
  failed: "失败",
};
const sources = { arxiv: "arXiv", demo: "演示数据", archive: "归档样例" };
const open = (t) =>
  ["queued", "running", "waiting_input", "retry"].includes(t.status);
const goalBy = (id) => data?.goal.find((g) => g.id === id);
const name = () =>
  goalBy(goal)?.topic ||
  recents.find((r) => r.session === session && r.goal === goal)?.title;
function toast(msg) {
  clearTimeout(toastTimer);
  $("toast").textContent = msg;
  $("toast").hidden = false;
  toastTimer = setTimeout(() => ($("toast").hidden = true), 3500);
}
function error(e) {
  if (e.name !== "AbortError") toast(e.message || "请求失败，请重试");
}
function request(body, method = "POST") {
  return {
    method,
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
    },
    body: JSON.stringify(body),
  };
}
async function api(path, body, method) {
  const options = body === undefined ? {} : request(body, method);
  let res;
  try {
    res = await fetch(path, options);
  } catch {
    res = await fetch(path, options);
  }
  const result = await res.json();
  if (!res.ok)
    throw Error(
      typeof result.detail === "string"
        ? result.detail
        : res.status === 409
          ? "状态已更新，请刷新后重试"
          : "请检查输入内容",
    );
  return result;
}
function theme(dark) {
  document.documentElement.classList.toggle("dark", dark);
  $("theme").innerHTML = icon(dark ? "sun" : "moon");
  localStorage.studyTheme = dark ? "dark" : "light";
}
theme(localStorage.studyTheme === "dark");
$("theme").onclick = () =>
  theme(!document.documentElement.classList.contains("dark"));
$("collapse").onclick = () => {
  document.body.classList.remove("menu");
  document.body.classList.add("collapsed");
};
$("expand").onclick = () => {
  document.body.classList.remove("collapsed");
  if (matchMedia("(max-width:720px)").matches)
    document.body.classList.add("menu");
};
$("scrim").onclick = () => document.body.classList.remove("menu");
$("find").onclick = () => {
  $("search").hidden = !$("search").hidden;
  $("search").value = "";
  renderNav();
  $("search").focus();
};
$("search").oninput = renderNav;
function renderNav() {
  const title = page === "chat" ? name() : pages[page][0];
  $("crumb").textContent = title || "Personal Assistant";
  $("crumb").classList.toggle("fallback", !title);
  const count = data?.question.filter((q) => q.status === "open").length || 0;
  $("bell").classList.toggle("unread", count > 0);
  $("return").hidden = page === "chat";
  const goals = document.querySelector('nav [data-page="goals"]');
  goals.classList.toggle("active", page === "goals");
  if (page === "goals") goals.setAttribute("aria-current", "page");
  else goals.removeAttribute("aria-current");
  $("recent").innerHTML =
    recents
      .map((r, i) => {
        const title = goalBy(r.goal)?.topic || r.title;
        if (
          !(title + " " + r.title)
            .toLowerCase()
            .includes($("search").value.trim().toLowerCase())
        )
          return "";
        return (
          '<button data-recent="' +
          i +
          '" title="' +
          esc(r.title) +
          '" class="' +
          (r.session === session && goal === r.goal && page === "chat"
            ? "active"
            : "") +
          '">' +
          icon(r.goal ? "target" : "chat") +
          "<span>" +
          esc(title) +
          "</span></button>"
        );
      })
      .join("") ||
    "<p>" + ($("search").value ? "没有匹配的会话" : "暂无会话") + "</p>";
}
function show(id) {
  $("options").hidePopover();

  page = id;
  for (let section of document.querySelectorAll("main>section"))
    section.hidden = section.id !== id;
  document.body.classList.remove("menu");
  renderNav();
}
function linked() {
  $("related").innerHTML =
    '<option value="">不关联目标</option>' +
    (data?.goal || [])
      .map(
        (g) =>
          '<option value="' +
          g.id +
          '">' +
          esc(g.topic) +
          " · " +
          g.id.slice(0, 5) +
          "</option>",
      )
      .join("");
  $("related").value = goal || "";
  $("linked").textContent = goalBy(goal)?.topic || "关联目标";
}
async function switchTo(s, g) {
  if (controller) {
    toast("请先停止当前回复");
    linked();
    return;
  }
  session = s;
  goal = g;
  sessionStorage.studySession = s;
  sessionStorage.studyGoal = g || "";
  $("message").value = "";
  resize();
  linked();
  show("chat");
  $("history").replaceChildren();
  $("chat").classList.add("blank");
  await history();
  $("message").focus();
}
$("new").onclick = () => switchTo(crypto.randomUUID(), null).catch(error);
$("related").onchange = (e) =>
  switchTo(session, e.target.value || null).catch(error);
$("bell").onclick = () => show("inbox");
document.addEventListener("keydown", (e) => {
  if ($("modal").open) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    $("new").click();
  }
  if (e.key === "Escape") document.body.classList.remove("menu");
});
function markdown(text) {
  return text
    .split("```")
    .map((part, i) =>
      i % 2
        ? "<pre><code>" +
          esc(part.replace(/^[a-zA-Z0-9+-]*\n/, "")) +
          "</code></pre>"
        : esc(part)
            .replace(/^#{1,5} (.+)$/gm, "<strong>$1</strong>")
            .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
            .replace(/`([^`\n]+)`/g, "<code>$1</code>"),
    )
    .join("");
}
function bottom() {
  $("thread").scrollTop = $("thread").scrollHeight;
}
async function history() {
  const stamp = ++historyVersion;
  let result = await api(
    "/history?session=" +
      encodeURIComponent(session) +
      (goal ? "&goal=" + encodeURIComponent(goal) : ""),
  );
  if (stamp !== historyVersion) return;
  rows = result.reverse();
  $("history").innerHTML = rows
    .map(
      (r, i) =>
        '<div class="me">' +
        esc(r.request.message) +
        '</div><div class="reply">' +
        markdown(r.reply) +
        '</div><button class="copy" data-copy="' +
        i +
        '">' +
        icon("copy") +
        "复制</button>",
    )
    .join("");
  $("chat").classList.toggle("blank", !rows.length && !controller);
  bottom();
}
function resize() {
  let m = $("message");
  m.style.height = "auto";
  m.style.height = m.scrollHeight + 2 + "px";
}
$("message").oninput = resize;
$("message").onkeydown = (e) => {
  if (
    e.key === "Enter" &&
    !e.shiftKey &&
    !e.isComposing &&
    !matchMedia("(pointer:coarse)").matches
  ) {
    e.preventDefault();
    $("talk").requestSubmit();
  }
};
$("stop").onclick = () => controller?.abort();
$("talk").onsubmit = async (e) => {
  e.preventDefault();
  let message = $("message").value.trim();
  if (!message || controller) return;
  const access = $("access").value;
  $("access").value = "none";
  controller = new AbortController();
  $("chat").classList.remove("blank");
  $("pending").hidden = false;
  $("sent").textContent = message;
  $("output").textContent = "";
  $("send").hidden = true;
  $("stop").hidden = false;
  $("message").value = "";
  resize();
  bottom();
  try {
    const res = await fetch("/chat", {
      ...request({ message, session, goal, tools: access }),
      signal: controller.signal,
    });
    if (!res.ok) throw Error("提交失败，请检查输入");
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += value;
      const frames = buffer.split("\n\n");
      buffer = frames.pop();
      for (let frame of frames) {
        const msg = JSON.parse(frame.split("data: ")[1]);
        if (frame.includes("event: failure")) throw Error(msg);
        const t = $("thread"),
          follow = t.scrollHeight - t.scrollTop - t.clientHeight < 100;
        $("output").textContent += msg;
        if (follow) bottom();
      }
    }
  } catch (err) {
    if (!$("message").value) $("message").value = message;
    error(err);
  } finally {
    controller = null;
    $("send").hidden = false;
    $("stop").hidden = true;
    await Promise.all([history(), refresh()]).catch(error);
    $("pending").hidden = true;
    resize();
    bottom();
  }
};
const btn = (path, label, cls = "") =>
  '<button class="' +
  cls +
  '" data-path="' +
  esc(path) +
  '">' +
  label +
  "</button>";
const head = (glyph, title, status, live = false) =>
  '<div class="heading"><h3>' +
  icon(glyph) +
  esc(title) +
  '</h3><span class="badge ' +
  (live ? "live" : "") +
  '">' +
  esc(status) +
  "</span></div>";
const empty = (glyph, title, desc) =>
  '<div class="empty">' +
  icon(glyph) +
  "<b>" +
  title +
  "</b>" +
  desc +
  "</div>";
const list = (xs, f, fallback = "") =>
  xs.map((x) => "<article>" + f(x) + "</article>").join("") || fallback;
function report(x) {
  let status = {
    matches: "检索完成",
    empty: "已查，无匹配论文",
    partial: "部分覆盖",
    unknown: "无法确认覆盖",
  }[x.coverage];
  return (
    "<details><summary>" +
    esc(x.topic) +
    " · " +
    date(x.due) +
    " · " +
    status +
    "</summary><p>" +
    (x.late ? "逾期补交" : "按期交付") +
    " · " +
    x.papers.length +
    " 篇可见" +
    (x.skipped ? " · 漏跑 " + x.skipped + " 期" : "") +
    " " +
    esc(x.scope) +
    "</p>" +
    x.papers
      .map(
        (p) =>
          "<p>" +
          (p.ref.startsWith("https://arxiv.org/abs/")
            ? '<a target="_blank" rel="noreferrer" href="' +
              esc(p.ref) +
              '">' +
              esc(p.title) +
              " ↗</a>"
            : esc(p.title + " " + p.ref)) +
          "</p>",
      )
      .join("") +
    Object.keys(x.start)
      .map(
        (s) =>
          "<p>" +
          esc(s) +
          " · " +
          date(x.start[s]) +
          " 至 " +
          date(x.until[s]) +
          (x.gaps[s] ? " · 待补查至 " + date(x.cutoff) : "") +
          "</p>",
      )
      .join("") +
    "<p>" +
    esc(x.notes.join(" ")) +
    "</p></details>"
  );
}
function progress(g) {
  // Show only current work and actionable issues in their owning goal.
  const current = data.task.filter(
    (t) => t.goal === g.id && t.period === g.due && t.revision === g.revision,
  );
  const tasks = current.filter(
    (t) =>
      open(t) ||
      (t.status === "failed" &&
        current.find((item) => item.kind === t.kind) === t),
  );
  return tasks
    .map((t) => {
      const q = data.question.find(
        (q) => q.task === t.id && q.status === "open",
      );
      const label = t.kind === "search" ? "论文检索" : "确认偏好";
      return (
        '<div class="progress"><span>' +
        label +
        " · " +
        state[t.status] +
        (t.status === "retry" ? " · " + date(t.ready) + " 重试" : "") +
        (t.done.length
          ? " · 已查 " + esc(t.done.map((s) => sources[s]).join("、"))
          : "") +
        (t.error ? " · " + esc(t.error) : "") +
        (q ? "<br>" + esc(q.text) + " · " + date(q.expires) + " 前" : "") +
        "</span>" +
        (q ? btn("/questions/" + q.id + "/answer", "回答") : "") +
        (open(t)
          ? btn("/tasks/" + t.id + "/cancel", "取消任务", "danger")
          : "") +
        "</div>"
      );
    })
    .join("");
}
function render() {
  renderNav();
  linked();
  $("mode").textContent = data.running ? "后台在线" : "后台已停止";
  $("mode").classList.toggle("online", data.running);
  $("model").textContent =
    data.mode === "stub"
      ? "演示模式"
      : {
          "deepseek-flash": "DeepSeek Flash",
          "deepseek-v4-flash": "DeepSeek Flash",
        }[data.model] ||
        data.model ||
        "远程模型";
  $("goalList").innerHTML = list(
    data.goal,
    (g) => {
      let url = "/goals/" + g.id;
      return (
        head("target", g.topic, state[g.status], g.status === "active") +
        '<p class="sub">' +
        esc(g.sources.map((s) => sources[s]).join("、")) +
        " · 截止 " +
        date(g.due) +
        " · 复查 " +
        date(g.next) +
        " · 预算剩余 " +
        g.remaining +
        "</p>" +
        "<p>长期 " +
        esc(g.scope || "不限") +
        "　 本期 " +
        esc(g.period_scope || "沿用长期") +
        "</p>" +
        '<div class="actions">' +
        btn(url + "/discuss", "讨论目标") +
        (g.status === "cancelled"
          ? ""
          : (g.status === "active"
              ? btn(url + "/pause", "暂停") +
                (g.blocked
                  ? btn(url + "/allow", "允许重新检索")
                  : btn(url + "/review", "立即复查"))
              : btn(url + "/resume", "恢复")) +
            btn(url + "/edit", "编辑") +
            btn(url + "/cancel", "取消目标", "danger")) +
        "</div>" +
        progress(g) +
        data.report
          .filter((x) => x.goal === g.id)
          .map(report)
          .join("")
      );
    },
    empty(
      "target",
      "还没有研究目标",
      "新建一份周报，持续追踪你关心的研究方向。",
    ),
  );
  $("plans").innerHTML = list(
    data.schedule,
    (s) =>
      head("calendar", s.text, s.enabled ? "已启用" : "已停用", s.enabled) +
      '<p class="sub">' +
      date(s.at) +
      " · " +
      ({ 0: "仅一次", 86400: "每天", 604800: "每周" }[s.interval] ||
        "每 " + s.interval + " 秒") +
      '</p><div class="actions">' +
      btn("/schedules/" + s.id + "/edit", "编辑") +
      btn("/schedules/" + s.id + "/toggle", s.enabled ? "禁用" : "启用") +
      "</div>",
    empty("calendar", "暂无固定计划", "按指定时间接收一次性或重复提醒。"),
  );
  $("connections").textContent = "本机设备 " + (data.device ? "在线" : "离线") + " · IMAP " + (data.mailbox ? "已配置" : "未配置");
  $("sources").innerHTML = list(
    data.permission,
    (p) =>
      head(
        "shield",
        sources[p.id],
        p.enabled ? "允许只读" : "已停用",
        p.enabled,
      ) +
      '<p class="sub">' +
      (p.id === "arxiv"
        ? "联网查询公开论文，发送检索主题与时间范围。"
        : "本地测试数据，不联网。") +
      '</p><div class="actions">' +
      btn(
        "/permissions/" + p.id + (p.enabled ? "/revoke" : "/grant"),
        p.enabled ? "停用" : "启用",
      ) +
      "</div>",
  );
  $("letters").innerHTML =
    list(
      data.question.filter((q) => q.status === "open"),
      (q) =>
        head("chat", q.text, "待答复", true) +
        '<p class="sub">' +
        esc(goalBy(q.goal)?.topic) +
        " · " +
        date(q.expires) +
        ' 前</p><div class="actions">' +
        btn("/questions/" + q.id + "/answer", "回答") +
        "</div>",
    ) +
      list(data.notice, (n) => head("bell", n.text, date(n.at))) +
      data.report.map(report).join("") ||
    empty("inbox", "收件箱是空的", "待答问题、周报与计划提醒会显示在这里。");
}
async function refresh() {
  let id = ++revision;
  const [snapshot, sessions] = await Promise.all([
    api("/state"),
    api("/sessions"),
  ]);
  if (id !== revision) return;
  data = snapshot;
  recents = sessions;
  if (goal && !goalBy(goal)) {
    goal = null;
    sessionStorage.studyGoal = "";
  }
  render();
}
function modal(title, html, apply, label = "保存") {
  $("title").textContent = title;
  $("fields").innerHTML = html;
  $("issue").textContent = "";
  $("save").hidden = !apply;
  $("save").textContent = label;
  $("back").textContent = apply ? "取消" : "关闭";
  $("editor").onsubmit = async (e) => {
    e.preventDefault();
    if (!apply) return;
    $("save").disabled = true;
    try {
      const result = await apply(Object.fromEntries(new FormData(e.target)));
      $("modal").close();
      toast(result?.accepted === false ? "问题已关闭，答复未生效" : "已保存");
      await refresh();
    } catch (err) {
      $("issue").textContent = err.message;
    } finally {
      $("save").disabled = false;
    }
  };
  if (!$("modal").open) $("modal").showModal();
  $("fields").querySelector("input")?.focus();
}
$("back").onclick = $("close").onclick = () => $("modal").close();
$("add").onclick = () =>
  modal(
    "添加到工作区",
    '<button data-do="create" type="button">' +
      icon("book") +
      '新建周报</button><button data-do="schedule" type="button">' +
      icon("calendar") +
      "新建提醒</button>",
  );
const field = (label, key, value = "", required = true, type = "text") =>
  "<label>" +
  esc(label) +
  "<input " +
  (required ? "required" : "") +
  ' maxlength="500" type="' +
  type +
  '" name="' +
  key +
  '" value="' +
  esc(value) +
  '"></label>';
function schedule(s) {
  const options = new Map([
    [0, "仅一次"],
    [86400, "每天"],
    [604800, "每周"],
  ]);
  if (s && !options.has(s.interval))
    options.set(s.interval, "每 " + s.interval + " 秒");
  modal(
    s ? "编辑提醒" : "新建提醒",
    field("提醒内容", "text", s?.text) +
      field(
        "提醒时间 · 本地时区",
        "at",
        local(s?.at || Date.now() / 1000 + 3600),
        true,
        "datetime-local",
      ) +
      '<label>重复<select name="interval">' +
      [...options]
        .map(
          ([n, label]) =>
            '<option value="' +
            n +
            '" ' +
            (n === s?.interval ? "selected" : "") +
            ">" +
            label +
            "</option>",
        )
        .join("") +
      "</select></label>",
    (x) => {
      let body = { ...x, at: Date.parse(x.at) / 1000, interval: +x.interval };
      return s
        ? api("/schedules/" + s.id, { ...body, version: s.version }, "PATCH")
        : api("/schedules", body);
    },
  );
}
function create() {
  let options = data.permission
    .filter((p) => p.enabled && p.id !== "archive")
    .map(
      (p) =>
        '<option value="' +
        p.id +
        '">' +
        (p.id === "demo" ? "演示数据（默认空）" : "arXiv · 联网只读") +
        "</option>",
    )
    .join("");
  if (!options) return toast("请先在来源权限中启用数据源");
  modal(
    "新建周报",
    field("研究主题", "topic") +
      '<label>论文来源<select name="source">' +
      options +
      "</select></label>" +
      field("待确认问题（可选）", "question", "", false) +
      '<p class="sub">每周五 18:00 按上海时间交付，检索至 17:59。远程模型会使用相关目标和论文资料。</p>',
    (x) =>
      api("/goals", {
        topic: x.topic,
        sources: [x.source],
        question: x.question || null,
        session,
      }),
    "创建周报",
  );
}
async function action(target) {
  const { page, path, do: op, recent, copy } = target.dataset;
  if (page) return show(page);
  if (recent !== undefined) {
    let r = recents[recent];
    return switchTo(r.session, r.goal);
  }
  if (copy !== undefined) {
    await navigator.clipboard.writeText(rows[copy].reply);
    return toast("已复制");
  }
  if (op === "create") return create();
  if (op === "schedule") return schedule();
  if (op === "compare") {
    $("message").value =
      "请从研究问题、方法和实验结果三个方面对比以下两篇论文：\n1. \n2. ";
    resize();
    $("message").focus();
    return;
  }
  if (!path) return;
  const [, kind, id, verb] = path.split("/"),
    g = goalBy(id),
    s = data.schedule.find((s) => s.id === id);
  if (verb === "discuss") return switchTo(session, id);
  if (verb === "answer")
    return modal(
      "回答问题",
      field(data.question.find((q) => q.id === id).text, "answer"),
      (x) => api(path, x),
      "提交答复",
    );
  if (verb === "edit") {
    if (s) return schedule(s);
    return modal(
      "编辑目标",
      field("主题", "topic", g.topic) +
        field("长期限定", "scope", g.scope, false) +
        field("本期限定", "period_scope", g.period_scope, false),
      (x) => {
        const changes = { version: g.version };
        for (const k of Object.keys(x))
          if (x[k] !== (g[k] ?? "")) changes[k] = x[k];
        if (Object.keys(changes).length === 1) return;
        return api("/goals/" + id, changes, "PATCH");
      },
    );
  }
  if (verb === "cancel" || verb === "revoke") {
    const label = verb === "revoke" ? "停用来源" : g ? "取消目标" : "取消任务";
    return modal(
      label,
      "<p>" +
        (verb === "revoke"
          ? "停止该来源的新检索，之后可以重新启用。"
          : g
            ? "停止该目标的所有关联任务。取消后无法恢复。"
            : "停止选中的任务。已取消的检索需要显式允许才能重新派发。") +
        "</p>",
      () => api(path, {}),
      "确认" + label,
    );
  }
  if (verb === "toggle")
    await api(
      "/schedules/" + id,
      { version: s.version, enabled: !s.enabled },
      "PATCH",
    );
  else if (verb === "allow")
    await api("/goals/" + id, { version: g.version, blocked: false }, "PATCH");
  else await api(path, {});
  await refresh();
}
document.addEventListener("click", (e) => {
  const button = e.target.closest(
    "button[data-path],button[data-page],button[data-do],button[data-recent],button[data-copy]",
  );
  if (button) action(button).catch(error);
});
const events = new EventSource("/events");
function reconnect() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => refresh().catch(error), 90);
}
for (let type of ["change", "snapshot"])
  events.addEventListener(type, reconnect);
events.onopen = reconnect;
events.onerror = () => {
  $("mode").textContent = "正在重连…";
  $("mode").classList.remove("online");
};
refresh().then(history).catch(error);
