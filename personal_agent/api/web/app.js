import { icon, draw } from "./art.js";
import { setupCalendar } from "./calendar.js";
const signed = await fetch("/auth/me");
if (!signed.ok) { location.replace("/"); throw Error("请登录"); }
const account = await signed.json();
if (sessionStorage.accountId !== account.id) {
  sessionStorage.removeItem("studySession");
  sessionStorage.removeItem("studyGoal");
  sessionStorage.accountId = account.id;
}
window.addEventListener("storage",e=>{ if(e.key==="accountChange") location.replace("/"); });
window.addEventListener("pageshow",e=>{ if(e.persisted) location.reload(); });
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
  calendar: ["日历", "calendar"],
  schedules: ["固定计划", "calendar"],
  settings: ["设置", "settings"],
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
      "X-Agent-Client":"web", "X-Account":account.id,
    },
    body: JSON.stringify(body),
  };
}
async function api(path, body, method) {
  const options = body === undefined ? {headers:{"X-Account":account.id}} : request(body, method);
  let res;
  try {
    res = await fetch(path, options);
  } catch {
    res = await fetch(path, options);
  }
  if(res.status===401) location.replace("/");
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
  $("crumb").hidden = page !== "chat";
  $("crumb").classList.toggle("fallback", !title);
  const count = data?.question.filter((q) => q.status === "open").length || 0;
  const latest = data?.notice.find(n => n.count)?.id;
  const seenKey = "digestSeen:" + account.id;
  if (page === "inbox" && latest) localStorage.setItem(seenKey, latest);
  $("bell").classList.toggle("unread", count > 0 || !!(latest && localStorage.getItem(seenKey) !== latest));
  $("return").hidden = page === "chat";
  document.querySelector('nav [data-page="calendar"]').classList.toggle("active", page==="calendar");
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
  const back = $("return");
  back.dataset.page = id === "schedules" ? "calendar" : "chat";
  back.title = id === "schedules" ? "返回日历" : "返回对话";
  back.setAttribute("aria-label", back.title);

  page = id;
  for (let section of document.querySelectorAll("main>section"))
    section.hidden = section.id !== id;
  document.body.classList.remove("menu");
  renderNav();
}
function linked() {
  const archived = goalBy(goal)?.status === "cancelled";
  $("related").innerHTML =
    '<option value="">不关联目标</option>' +
    (data?.goal || []).filter(g => g.status !== "cancelled")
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
  if (archived) $("related").selectedIndex = -1;
  $("message").disabled = $("send").disabled = archived;
  $("message").placeholder = archived ? "目标已取消，打开新对话继续" : "输入消息…";
  $("linked").textContent = archived ? "历史对话" : goalBy(goal)?.topic || "关联目标";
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
  $("access").selectedIndex = 0;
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
      ...request({ message, session, goal, tools: access, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }),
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
const guide = '<a href="https://github.com/genggeng17/personal-agent-runtime/blob/main/docs/设备与部署.md" target="_blank" rel="noreferrer">查看接入指南 ↗</a>';
const services = {
  arxiv: ["book", "检索公开论文。关闭后周报也将停止查询 arXiv。"],
  web: ["search", "使用 Exa 搜索网页，查询词会发送给搜索服务。"],
  github: ["tasks", "搜索公开仓库，不使用个人账号。"],
  personal_github: ["shield", "列出账号可见的最近 30 个仓库，包括私有仓库的名称和链接。"],
  mail: ["inbox", "按需读取邮件。授权后可单独开启新消息监听和批量汇总。"],
  files: ["panel", "只读访问你选择的共享文件夹。", "请在电脑上重新选择共享文件夹。"],
  zotero: ["book", "搜索文献并读取条目信息。", "请先在电脑上接入 Zotero，再回来授权。"],
  obsidian: ["compose", "搜索笔记并读取内容。", "请先在电脑上接入 Obsidian，再回来授权。"],
};
function connectionRow(item) {
  const [glyph, text] = services[item.id];
  const cloud = ["mail","personal_github"].includes(item.id);
  const status = item.locked ? "密钥不可用" : item.enabled ? (item.ready ? "已授权" : "已授权 · 离线")
    : item.ready ? "待授权" : ["mail", "personal_github"].includes(item.id) ? "未配置" : "未连接";
  const button = item.builtin
    ? `<button type="button" class="switch" role="switch" aria-label="${esc(item.label)}" aria-checked="${item.enabled}" data-do="toggleService" data-id="${item.id}"></button>`
    : cloud && !item.ready ? `<button class="serviceAction" data-do="bind" data-id="${item.id}">绑定</button>`
    : `<button type="button" class="serviceAction" data-do="grant" data-id="${item.id}">${item.enabled ? "撤销授权" : item.ready ? "授权" : "如何连接"}</button>`;
  const manage = cloud && (item.ready || item.bound) ? `<div class="listener">
    ${item.ready ? `<button data-do="bind" data-id="${item.id}">${item.bound ? "更换凭据" : "绑定个人账号"}</button>` : ""}
    ${item.bound && item.ready ? `<button data-do="retest" data-id="${item.id}">测试连接</button>` : ""}
    ${item.bound ? `<button data-do="unbind" data-id="${item.id}">解绑</button>` : ""}
    </div>` : "";
  const watch = data.listeners?.[item.id];
  const listener = watch && item.ready && item.enabled
    ? `<div class="listener">
        <button data-do="listen" data-id="${item.id}">${watch.enabled ? "停止监听" : "开启新消息监听"}</button>
        <small>${esc(watch.error || (watch.enabled
          ? (watch.review ? (watch.bodies ? "审议含正文" : "审议标题") : watch.summarize ? "模型摘要" : "仅汇总") + " · 待处理 " + watch.pending + " 条 · 上次同步 " + date(watch.last)
          : "后台监听已关闭"))}</small>
      </div>` : "";
  return `<div class="serviceIcon">${icon(glyph)}</div><div class="serviceText">
    <strong>${esc(item.label)}</strong>${item.builtin ? "" : `<small>${status}${item.hint ? " · "+esc(item.hint) : ""}</small>`}
    <p class="sub">${text}</p>${manage}${listener}</div>${button}`;
}
function renderConnections() {
  const items = data.connections;
  const personal = items.filter(x => !x.builtin);
  $("sources").innerHTML = list(items.filter(x => x.builtin), connectionRow);
  const cloud = x => ["mail", "personal_github"].includes(x.id);
  $("connections").innerHTML = list(personal.filter(cloud), connectionRow);
  $("computer").hidden = !account.admin;
  $("pair").hidden = data.device;
  $("deviceServices").innerHTML = account.admin
    ? list(personal.filter(x => !cloud(x) && (data.device || x.enabled)), connectionRow) : "";
  $("deviceServices").hidden = !$("deviceServices").childElementCount;
  $("nodeState").textContent = data.device ? "已连接" : "未连接";
  $("nodeState").classList.toggle("live", data.device);
  if (data.device && $("modal").open && $("pairCode")) {
    $("modal").close();
    toast("电脑已连接，请选择要授权的服务");
  }
  const picker = $("access");
  const previous = picker.value;
  const choices = [
    ...(items.some(x => x.builtin && x.enabled) ? [["web", "自动检索"]] : []),
    ["none", "关闭检索"],
    ...personal.filter(x => x.enabled && x.ready).map(x => [x.mode, x.label]),
  ];
  const hadPublic = !!picker.querySelector('option[value="web"]');
  picker.replaceChildren(...choices.map(([value, label]) => new Option(label, value)));
  picker.value = !hadPublic && previous === "none" ? choices[0][0]
    : choices.some(([value]) => value === previous) ? previous : "none";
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
    data.goal.filter(g => g.status !== "cancelled"),
    (g) => {
      let url = "/goals/" + g.id;
      return (
        head("target", g.topic, state[g.status], g.status === "active") +
        (g.kind === "general" ? '<p class="sub">' + esc(g.scope || "通用目标") + "</p>" :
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
        "</p>") +
        '<div class="actions">' +
        btn(url + "/discuss", "讨论目标") +
        (g.status === "active"
              ? btn(url + "/pause", "暂停") +
                (g.kind === "general" ? "" : g.blocked
                  ? btn(url + "/allow", "允许重新检索")
                  : btn(url + "/review", "立即复查"))
              : btn(url + "/resume", "恢复")) +
            btn(url + "/edit", "编辑") +
            btn(url + "/cancel", "取消目标", "danger") +
        "</div>" +
        (g.kind === "general" ? "" : progress(g)) +
        data.report
          .filter((x) => x.goal === g.id)
          .map(report)
          .join("")
      );
    },
    empty(
      "target",
      "还没有目标",
      "写下想完成的事，在不同对话中关联同一个目标。",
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
  renderConnections();
  renderCalendar(data);
  const expanded = new Set([...$("letters").querySelectorAll("details[open][data-digest]")].map(el => el.dataset.digest));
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
      list(data.notice, (n) => head("bell", n.text, date(n.at)) +
        (n.detail ? `<details data-digest="${esc(n.id)}" ${expanded.has(n.id)?"open":""}><summary>查看汇总</summary><p class="digest">` + esc(n.detail) + '</p></details>' : "") + suggestions(n)) +
      data.report.map(report).join("") ||
    empty("inbox", "收件箱是空的", "待答问题、提醒和最新进展会显示在这里。");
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
  if (goal && goalBy(goal)?.status === "cancelled" && page === "goals" && !controller) {
    session = sessionStorage.studySession = crypto.randomUUID();
    goal = null;
    sessionStorage.studyGoal = "";
    await history();
  }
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
      icon("target") +
      '新建目标</button><button data-do="schedule" type="button">' +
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
    .filter((p) => p.enabled && (p.id === "arxiv" || (data.mode === "stub" && p.id === "demo")))
    .sort((a, b) => a.id.localeCompare(b.id))
    .map(
      (p) =>
        '<option value="' +
        p.id +
        '">' +
        (p.id === "demo" ? "演示数据（空）" : "arXiv · 联网只读") +
        "</option>",
    )
    .join("");
  modal(
    "新建目标",
    field("目标名称", "topic") +
      '<label>类型<select name="kind"><option value="general">通用目标</option>' +
      '<option value="weekly">论文周报</option></select></label>' +
      '<div id="generalFields"><label>目标说明（可选）<textarea name="scope" rows="3" maxlength="500" placeholder="希望达到什么结果？有哪些要求？"></textarea></label>' +
      '<p class="sub">关联对话后，助手会参考目标和说明。通用目标不会自动运行后台任务。</p></div>' +
      '<div id="weeklyFields" hidden><label>论文来源<select name="source">' +
      (options || '<option value="">请先在设置中启用 arXiv</option>') +
      "</select></label>" +
      field("待确认问题（可选）", "question", "", false) +
      '<p class="sub">每周五 18:00 按上海时间交付，检索至 17:59。远程模型会使用相关目标和论文资料。</p></div>',
    (x) => {
      const base = { topic: x.topic, kind: x.kind, session };
      if (x.kind === "general") return api("/goals", { ...base, scope: x.scope });
      if (!x.source) throw Error("请先在设置中启用 arXiv");
      return api("/goals", { ...base, sources: [x.source], question: x.question || null });
    },
    "创建目标",
  );
  $("editor").elements.kind.onchange = (e) => {
    $("generalFields").hidden = e.target.value !== "general";
    $("weeklyFields").hidden = e.target.value === "general";
  };
}
function binding(item) {
  const mail = item.id === "mail";
  const send = (op, values) => api("/connections/"+item.id+"/credentials", {...values, op, version:item.version});
  modal("绑定 · " + item.label,
    (mail ? `<p class="sub">先在邮箱设置中开启 IMAP，生成客户端授权码。支持 QQ、Foxmail、163、126、yeah.net、新浪、139、阿里云和 Gmail 个人邮箱。</p>
      <label>邮箱地址<input type="email" name="user" autocomplete="off" maxlength="254" required placeholder="name@qq.com"></label>`
    : `<p class="sub">在 <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noreferrer">GitHub 创建细粒度令牌 ↗</a>，只选择需要的仓库，保留只读 Metadata 权限即可。请设置有效期。</p>`) +
    `<label>${mail ? "客户端授权码或应用专用密码" : "个人访问令牌"}<input name="secret" type="password" required maxlength="500" autocomplete="new-password"></label>
    <button type="button" id="probe">测试连接</button><p class="sub" id="probeResult" role="status"></p>
    <p class="sub">测试仅验证读取权限。绑定后服务器加密保存凭据，允许助手按需读取${mail ? "邮件，后台监听需另行开启" : "仓库列表"}。使用时结果会发送给模型。</p>
    ${item.ready ? "<p>保存将替换当前连接并停止原监听。</p>" : ""}`,
    x => send("bind",x), "绑定并授权");
  const probe=$("probe"), result=$("probeResult"), form=$("editor");
  form.oninput=()=>{result.textContent="";};
  probe.onclick=async()=>{
    if (!form.reportValidity()) return;
    probe.disabled=true;
    result.textContent="正在连接…";
    const values=Object.fromEntries(new FormData(form));
    try {
      await send("test",values);
      if (result.textContent) result.textContent="连接成功，尚未保存";
    } catch(err) {
      result.textContent=err.message;
    } finally {
      probe.disabled=false;
    }
  };
}
$("modal").addEventListener("close",()=>{
  $("editor").oninput=null;
  $("fields").querySelectorAll('input[type="password"]').forEach(el=>{el.value="";});
});
function suggestions(n) {
  return (n.actions||[]).map((a,i)=>{
    if(a.status==="dismissed") return "";
    const button=(choice,label)=>`<button data-do="decision" data-id="${n.id}" data-index="${i}" data-choice="${choice}">${label}</button>`;
    const label={todo:"待办",reminder:"提醒",appointment:"日程"}[a.kind];
    return `<div class="proposal"><strong>${label} · ${esc(a.title)}</strong>
      <p class="sub">第 ${a.index+1} 封邮件${a.kind==="todo" ? "" : " · "+date(a.start)}${a.kind==="appointment" ? " – "+date(a.end) : ""}</p>
      <div class="actions">${a.status==="pending" ? button("accept","确认"+label)+button("dismiss","忽略") :
        a.status==="done" ? "已完成" : a.kind==="todo" ? button("complete","标记完成") : "已采纳"}</div></div>`;
  }).join("");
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
  if(op==="decision") {
    const {id,index,choice}=target.dataset;
    const a=data.notice.find(n=>n.id===id).actions[index];
    const send=(x={})=>api("/notices/"+id+"/decision",{action:choice,index:+index,...x});
    if(choice==="accept" && a.kind==="appointment") {
      const events=data.appointment.filter(e=>e.end>Date.now()/1000);
      return modal("确认日程",`<p>${esc(a.title)}</p><p>${date(a.start)} – ${date(a.end)}</p>
        <label>保存方式<select name="event"><option value="">新建日程</option>
        ${events.map(e=>`<option value="${e.id}">更新 · ${esc(e.title)} · ${date(e.start)}</option>`).join("")}</select></label>
        <p class="sub">选择已有日程会替换其标题和时间，保留备注与提醒设置。</p>`, x=>{
          const old=events.find(e=>e.id===x.event);
          return send(old ? {appointment:old.id,version:old.version} : {});
        });
    }
    await send();
    return refresh();
  }
  if(op==="retest") {
    const item=data.connections.find(x=>x.id===target.dataset.id);
    target.disabled=true;
    try {
      await api("/connections/"+item.id+"/credentials",{op,version:item.version});
      toast("连接正常，授权状态未变");
    } finally { target.disabled=false; }
    return;
  }
  if(op==="bind" || op==="unbind") {
    const item=data.connections.find(x=>x.id===target.dataset.id);
    if(op==="bind") return binding(item);
    return modal("解绑 · "+item.label,"<p>删除此账号保存的凭据并撤权，停止监听并清空队列。已有会话和通知保留。若要使令牌或授权码彻底失效，请同时在服务商处撤销。</p>",
      ()=>api("/connections/"+item.id+"/credentials",{op:"unbind",version:item.version}),"确认解绑");
  }
  if (op === "listen") {
    const item = data.connections.find(x => x.id === target.dataset.id);
    const watch = data.listeners[item.id];
    return modal(watch.enabled ? "停止后台监听" : "开启后台监听",
      watch.enabled ? "<p>停止同步并清空未处理的消息。已交付的汇总保留。重新开启只收之后的新消息。</p>"
        : `<p>服务器每 30 秒检查一次收件箱，默认只读取新邮件的发件人和主题。退出登录后仍会运行。</p>
           <p>首条入队后等待 ${watch.window} 秒，满 ${watch.limit} 条提前汇总到站内收件箱。</p>
           ${data.mode === "model" ? `<label>处理方式<select name="mode">
           <option value="">仅汇总，不调用模型</option><option value="summary">模型摘要</option>
           <option value="review">Agent 审议标题</option><option value="body">Agent 审议并按需读正文</option></select></label>
           <p class="sub">模型处理会产生费用，发送发件人和主题。审议还会发送活跃目标及全局记忆，可建议待办、提醒或日程。允许正文时每批最多追加 3 封正文片段。操作需在收件箱确认。</p>` : ""}`,
      x => api("/connections/" + item.id + "/listener", {
        enabled: !watch.enabled, version: watch.version, grant: item.version, summarize: x.mode==="summary",
        review:["review","body"].includes(x.mode), bodies:x.mode==="body",
      }, "PATCH"), watch.enabled ? "停止并清空" : "确认开启");
  }
  if (op === "toggleService" || op === "grant") {
    const item = data.connections.find(x => x.id === target.dataset.id);
    const save = () => api("/connections/" + item.id, {
      enabled: !item.enabled, version: item.version, scope: item.scope,
    }, "PATCH");
    if (item.builtin) {
      target.disabled = true;
      try {
        await save();
      } finally {
        await refresh();
        document.querySelector(`#sources [data-id="${item.id}"]`)?.focus({preventScroll:true});
      }
      return;
    }
    if (!account.admin && !item.ready) {
      return modal(item.label, "<p>当前账号没有独立的连接配置。管理员的私人账号和设备仅限本人使用。</p>");
    }
    if (!item.enabled && !item.ready) {
      return modal("连接 " + item.label, "<p>" + services[item.id][2] + "</p>" + guide);
    }
    const label = item.enabled ? "撤销授权" : "授权";
    const tools = item.tools.length ? "<p>允许调用 " + esc(item.tools.join("、")) + "</p>" : "";
    return modal(label + " · " + item.label, item.enabled
      ? `<p>停止后续调用及后台监听，清空待处理消息。已保存的会话和汇总保留。${item.bound ? "凭据仍加密保留，可选择解绑删除。" : ""}</p>`
      : "<p>" + services[item.id][1] + " 结果会发送给模型，授权保留至撤销。</p>" + tools,
      save, "确认" + label);
  }
  if (op === "create") return create();
  if (op === "schedule") return schedule();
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
      g.kind === "general"
        ? field("目标名称", "topic", g.topic) + field("目标说明", "scope", g.scope, false)
        : field("主题", "topic", g.topic) +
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
            ? "目标将从 Goals 移除，相关任务会停止。历史对话保留，取消后无法恢复。"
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
const renderCalendar=setupCalendar({api,modal,esc,btn});
$("accountName").textContent=account.username;
$("accountLabel").textContent=account.username + (account.admin ? " · 管理员" : " · 成员");
$("inviteButton").hidden=!account.admin;
$("inviteButton").onclick=async()=>{
  try {
    const invitation=await api("/auth/invites",{});
    modal("邀请新成员",'<p>此码仅可使用一次，24 小时内有效。注册后拥有独立空间。</p><label>邀请码<input id="inviteCode" readonly value="'+esc(invitation.code)+'"></label><button type="button" id="copyInvitation">复制邀请码</button>');
    $("copyInvitation").onclick=async()=>{
      $("inviteCode").select();
      try { await navigator.clipboard.writeText(invitation.code); toast("邀请码已复制"); }
      catch { toast("邀请码已选中，请手动复制"); }
    };
  } catch(e) { error(e); }
};
$("pair").onclick = async () => {
  const button = $("pair");
  button.disabled = true;
  try {
    const {code} = await api("/device/pair", {});
    const url = new URL("/node", location.href);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    const command = 'mkdir -p "$HOME/AgentShare" && uv run --locked python -m personal_agent.node ' +
      url.href + ' "$HOME/AgentShare" --pair';
    modal("连接个人电脑", `
      <p>在电脑的项目目录中运行下方命令，按提示粘贴配对码。默认共享主目录下的 AgentShare 文件夹。</p>
      <pre id="pairCommand">${esc(command)}</pre>
      <button type="button" id="copyCommand">复制命令</button>
      <label>一次性配对码 · 5 分钟有效<input readonly id="pairCode" value="${esc(code)}"></label>
      <button type="button" id="copyCode">复制配对码</button>
      <p class="sub">连接后在这里授权，退出电脑端程序即断开。请勿分享配对码。</p>${guide}`);
    $("modal").addEventListener("close", () => {
      if ($("pairCode")) $("fields").replaceChildren();
    }, {once:true});
    for (const [id, value] of [["copyCode", code], ["copyCommand", command]]) {
      $(id).onclick = async () => {
        try { await navigator.clipboard.writeText(value); $(id).textContent = "已复制"; }
        catch { toast("请手动复制"); }
      };
    }
  } catch(e) { error(e); }
  finally { button.disabled = false; }
};
$("logout").onclick=async()=>{
  try {
    await api("/auth/logout",{});
    localStorage.setItem("accountChange",crypto.randomUUID());
    location.replace("/");
  } catch(e) { error(e); }
};
const events = new EventSource("/events");
function reconnect() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => refresh().catch(error), 90);
}
for (let type of ["change", "snapshot"])
  events.addEventListener(type, reconnect);
events.onopen = reconnect;
events.onerror = () => {
  api("/auth/me").catch(()=>{});
  $("mode").textContent = "正在重连…";
  $("mode").classList.remove("online");
};
refresh().then(history).catch(error);
