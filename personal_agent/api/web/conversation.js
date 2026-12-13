import { icon } from "./art.js";

const escapeText = text => text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
const inline = text => escapeText(text)
  .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
  .replace(/`([^`\n]+)`/g, "<code>$1</code>");

function markdown(text) {
  return text.split("```").map((part, i) => {
    if (i % 2) return "<pre><code>" + escapeText(part.replace(/^[a-zA-Z0-9+-]*\n/, "")) + "</code></pre>";
    const blocks = [];
    let list = "";
    const lines = part.trim().split(/\r?\n/);
    const cells = line => line.trim().replace(/^\||\|$/g, "").split("|").map(x => x.trim());
    for (let n=0; n<lines.length; n++) {
      const line = lines[n];
      if (!list && line.includes("|") && lines[n+1]?.includes("|") &&
          cells(lines[n+1]).every(x => /^:?-{3,}:?$/.test(x))) {
        const row = (value, tag) => "<tr>" + cells(value)
          .map(x => "<" + tag + ">" + inline(x) + "</" + tag + ">").join("") + "</tr>";
        blocks.push('<div class="replyTable"><table><thead>',row(line,"th"),"</thead><tbody>");
        n++;
        while (lines[n+1]?.includes("|")) blocks.push(row(lines[++n],"td"));
        blocks.push("</tbody></table></div>");
        continue;
      }
      const item = line.match(/^\s*(?:([-*])|(\d+)[.)])\s+(.+)/);
      const tag = item ? (item[1] ? "ul" : "ol") : "";
      if (list && tag !== list) blocks.push("</" + list + ">");
      if (tag && tag !== list) blocks.push(tag === "ol" ? '<ol start="' + item[2] + '">' : "<ul>");
      list = tag;
      if (item) blocks.push("<li>" + inline(item[3]) + "</li>");
      else if (/^#{1,6} /.test(line)) blocks.push("<h3>" + inline(line.replace(/^#+ /,"")) + "</h3>");
      else if (line.trim()) blocks.push("<div>" + inline(line) + "</div>");
      else blocks.push('<div class="paragraphBreak"></div>');
    }
    if (list) blocks.push("</" + list + ">");
    return blocks.join("");
  }).join("");
}

export function conversation(accountId, initiallyFolded = []) {
  const history = document.getElementById("history");
  const all = document.getElementById("foldAll");
  const key = "folded:" + accountId;
  let saved = initiallyFolded;
  try { saved = JSON.parse(sessionStorage.getItem(key) || JSON.stringify(initiallyFolded)); } catch {}
  const folded = new Set(Array.isArray(saved) ? saved : []);
  let turns = [];

  function syncAll() {
    const collapse = turns.some(t => !folded.has(t.id));
    all.title = collapse ? "全部折叠" : "全部展开";
    all.setAttribute("aria-label", all.title);
    all.dataset.collapse = String(collapse);
    all.innerHTML = icon(collapse ? "fold" : "unfold");
    all.hidden = turns.length < 2 || document.getElementById("chat").hidden;
  }

  function setFold(index, collapse) {
    const id = turns[index].id;
    if (collapse) folded.add(id);
    else folded.delete(id);
    const turn = history.children[index];
    const toggle = turn.querySelector(".fold");
    toggle.setAttribute("aria-expanded", String(!collapse));
    toggle.title = collapse ? "展开回复" : "折叠回复";
    toggle.setAttribute("aria-label", toggle.title + " · 第 " + (index + 1) + " 轮");
    turn.querySelector(".reply").hidden = collapse;
    turn.querySelector(".preview").hidden = !collapse;
  }

  function save() {
    try { sessionStorage.setItem(key, JSON.stringify([...folded].slice(-300))); } catch {}
    syncAll();
  }

  history.addEventListener("click", event => {
    const button = event.target.closest(".fold, .foldEnd");
    if (!button) return;
    const turn = button.closest(".turn");
    const index = Number(turn.dataset.index);
    setFold(index, !folded.has(turns[index].id));
    save();
    const toggle = turn.querySelector(".fold");
    if (button !== toggle) toggle.focus({preventScroll:true});
    if (turn.getBoundingClientRect().top < history.parentElement.getBoundingClientRect().top)
      turn.scrollIntoView({block:"start"});
  });
  all.onclick = () => {
    const collapse = all.dataset.collapse === "true";
    const thread = history.parentElement;
    const anchor = [...history.children].find(t => t.getBoundingClientRect().bottom > thread.getBoundingClientRect().top);
    turns.forEach((_, i) => setFold(i, collapse));
    save();
    anchor?.scrollIntoView({block:"start"});
  };

  function render(rows) {
    turns = rows;
    history.innerHTML = rows.map((r,i) => {
      const preview = r.reply.replace(/[`*#]+/g, "").replace(/\s+/g," ").trim().slice(0,120);
      return `<div class="turn" data-index="${i}">
        <div class="me">${escapeText(r.request.message)}</div>
        <div class="answerBar">
          <button class="fold" aria-controls="reply-${i}">
            ${icon("spark")}<span class="assistantName">Personal Assistant</span>${icon("down")}
            <span class="preview" hidden>${escapeText(preview)}</span>
          </button>
          <button class="copy" title="复制完整回复" aria-label="复制完整回复" data-copy="${i}">${icon("copy")}</button>
        </div>
        <div id="reply-${i}" class="reply">${markdown(r.reply)}${r.reply.length > 420 || r.reply.split("\n").length > 12 ? '<button class="foldEnd">'+icon("down")+'收起回复</button>' : ""}</div>
      </div>`;
    }).join("");
    rows.forEach((r,i) => setFold(i, folded.has(r.id)));
    syncAll();
  }
  return {render, syncAll};
}
