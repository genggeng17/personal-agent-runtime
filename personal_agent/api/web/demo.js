import { icon, draw } from "./art.js";
import { conversation } from "./conversation.js";
import { examples, agenda } from "./examples.js";
import { setupCalendar } from "./calendar.js";

const $ = id => document.getElementById(id);
draw();
const chat = conversation("demo", ["example-0-0"]);
let index = 0;
const turns = examples.map((example,i) => example.turns.map(([message,reply],n) =>
  ({id:"example-"+i+"-"+n,request:{message},reply})));

function show(page) {
  document.body.classList.remove("menu");
  for (const section of document.querySelectorAll("main>section")) section.hidden = section.id !== page;
  $("return").hidden = page === "chat";
  $("crumb").textContent = page === "chat" ? examples[index].title : "";
  $("openGoals").classList.toggle("active",page === "goals");
  $("openCalendar").classList.toggle("active",page === "calendar");
  [...$("recent").children].forEach((button,i) => button.classList.toggle("active",page==="chat" && i===index));
  chat.syncAll();
}

function openChat(i) {
  index = i;
  const item = examples[i];
  show("chat");
  chat.render(turns[i]);
  if (item.change) {
    const note = document.createElement("div");
    note.className = "change";
    note.textContent = item.change;
    $("history").children[1].prepend(note);
  }
  $("demoLabel").textContent = (i+1)+" / "+examples.length+" · "+(item.day ? "日历指令" : "DeepSeek Flash");
  $("relatedDemo").hidden = !(item.scope || item.day);
  $("relatedDemo").textContent = item.scope ? "查看目标" : "查看日历";
  $("thread").scrollTop = 0;
}

examples.forEach((item,i) => {
  const button = document.createElement("button");
  button.dataset.recent = i;
  button.innerHTML = icon(item.scope ? "target" : item.day ? "calendar" : "chat") + "<span></span>";
  button.lastElementChild.textContent = item.title;
  button.onclick = () => openChat(i);
  $("recent").append(button);
  if (item.scope) {
    const article = document.createElement("article");
    article.innerHTML = '<h3></h3><p class="sub"></p><button class="demoLink">讨论目标 →</button>';
    article.querySelector("h3").textContent = item.title;
    article.querySelector("p").textContent = item.scope;
    article.querySelector("button").onclick = () => openChat(i);
    $("goalList").append(article);
  }
});

// Replay the sample's Shanghai wall times even on devices in other time zones.
const wallTime = t => {
  const d = new Date((t + 8*3600)*1000);
  return new Date(d.getUTCFullYear(),d.getUTCMonth(),d.getUTCDate(),d.getUTCHours(),d.getUTCMinutes()).getTime()/1000;
};
const renderCalendar = setupCalendar({
  readOnly:true, initialDate:new Date(2026,11,14,12),btn:()=>"",
  esc: text => String(text).replaceAll("&","&amp;").replaceAll("<","&lt;")
});
renderCalendar({
  appointment:agenda.appointment.map(a=>({...a,start:wallTime(a.start),end:wallTime(a.end)})),
  schedule:agenda.schedule.map(s=>({...s,at:wallTime(s.at)}))
});
$("days").addEventListener("click", e=>{
  const day = e.target.closest("button")?.dataset.day;
  const i = examples.findIndex(item=>item.day && day==="2026-12-"+item.day);
  $("source").hidden = i<0;
  $("source").onclick = ()=>openChat(i);
});
$("openCalendar").onclick = ()=>{
  show("calendar");
  document.querySelector('[data-day="2026-12-'+(examples[index].day || 14)+'"]').click();
  $("calendar").scrollTop = 0;
};
$("openGoals").onclick = ()=>show("goals");
$("return").onclick = ()=>show("chat");
$("relatedDemo").onclick = ()=>$(examples[index].scope ? "openGoals":"openCalendar").click();
$("nextDemo").onclick = ()=>openChat((index+1)%examples.length);
$("toggleRecent").onclick = ()=>{
  $("recent").hidden = !$("recent").hidden;
  $("toggleRecent").setAttribute("aria-expanded",String(!$("recent").hidden));
};
$("theme").onclick = ()=>{
  $("theme").innerHTML = icon(document.documentElement.classList.toggle("dark") ? "sun":"moon");
};
$("expand").onclick = ()=>{
  document.body.classList.remove("collapsed");
  document.body.classList.toggle("menu", matchMedia("(max-width:720px)").matches);
};
$("collapse").onclick = ()=>{
  document.body.classList.remove("menu");
  document.body.classList.add("collapsed");
};
$("scrim").onclick = ()=>document.body.classList.remove("menu");
document.addEventListener("keydown",e=>{if(e.key==="Escape") $("scrim").click();});
$("history").addEventListener("click",async e=>{
  const button = e.target.closest("[data-copy]");
  if (!button) return;
  try {
    await navigator.clipboard.writeText(turns[index][button.dataset.copy].reply);
    button.textContent="已复制";
  } catch { button.textContent="请手动复制"; }
  setTimeout(()=>button.innerHTML=icon("copy"),1600);
});
if (location.protocol==="file:") $("exit").hidden=true;
openChat(0);
