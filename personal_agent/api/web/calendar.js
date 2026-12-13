const $ = id => document.getElementById(id);
const pad = n => String(n).padStart(2, "0");
const stamp = d => [d.getFullYear(), pad(d.getMonth()+1), pad(d.getDate())].join("-");
const day = t => new Date(t*1000);
const hour = t => day(t).toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit",hour12:false});
const local = d => stamp(d) + "T" + pad(d.getHours()) + ":" + pad(d.getMinutes());

const today = () => new Date();

export function setupCalendar({api,modal,esc,btn,readOnly=false,initialDate=new Date()}) {
  let selected = initialDate, state;
  function edit(item) {
    const start = item ? day(item.start) : new Date(selected);
    if (!item) {
      start.setHours(9,0,0,0);
      if (stamp(selected) === stamp(today()) && start < today()) {
        start.setHours(today().getHours(), today().getMinutes()+5);
        if (stamp(start)!==stamp(selected)) start.setTime(new Date(stamp(selected)+"T23:59").getTime());
      }
    }
    const end = item ? day(item.end) : new Date(start.getTime()+3600000);
    modal(item ? "编辑日程" : "新建日程",
      `<label>标题<input name="title" required maxlength="100" placeholder="例如，朋友聚餐" value="${esc(item?.title)}"></label>
      <label>开始时间<input type="datetime-local" name="start" required value="${local(start)}"></label>
      <label>结束时间<input type="datetime-local" name="end" required value="${local(end)}"></label>
      <label>备注<textarea name="notes" rows="2" maxlength="1000" placeholder="地点、会议链接或其他信息">${esc(item?.notes)}</textarea></label>
      <label class="remindLine"><input type="checkbox" name="remind" ${item?.remind ? "checked" : ""}>开始时在收件箱提醒</label>
      <p class="sub">使用本地时区 · ${esc(Intl.DateTimeFormat().resolvedOptions().timeZone)}</p>`,
      async x => {
        const body = {...x, start: Date.parse(x.start)/1000, end: Date.parse(x.end)/1000, remind: !!x.remind};
        if (!(body.end > body.start)) throw Error("结束时间须晚于开始时间");
        const result = item ? await api("/appointments/"+item.id,{...body,version:item.version},"PATCH")
          : await api("/appointments",body);
        selected = day(result.start);
        return result;
      });
    const form = $("editor");
    form.elements.start.onchange = () => {
      const t = Date.parse(form.elements.start.value);
      if (Number.isFinite(t)) form.elements.end.value = local(new Date(t + (end-start)));
    };
  }
  function render(data) {
    state=data;
    const y=selected.getFullYear(), m=selected.getMonth(), first=new Date(y,m,1);
    $("calMonth").textContent=y+" 年 "+(m+1)+" 月";
    const offset=(first.getDay()+6)%7;
    const entries=[...data.appointment,...data.schedule.filter(s=>s.enabled).map(s=>({
      title:s.text,start:s.at,end:s.at+1,reminder:true,id:s.id,
    }))].sort((a,b)=>a.start-b.start);
    const onDate = d => {
      const lo=new Date(d.getFullYear(),d.getMonth(),d.getDate()).getTime()/1000;
      const hi=new Date(d.getFullYear(),d.getMonth(),d.getDate()+1).getTime()/1000;
      return entries.filter(item=>item.start<hi && item.end>lo);
    };
    const count=Math.ceil((offset+new Date(y,m+1,0).getDate())/7)*7;
    $("days").innerHTML=Array.from({length:count},(_,i)=>{
      const d=new Date(y,m,1-offset+i), key=stamp(d), items=onDate(d);
      return `<button data-day="${key}" class="${d.getMonth()!==m?"otherMonth":""} ${key===stamp(today())?"today":""}"
        aria-label="${key}，${items.length} 项" aria-pressed="${key===stamp(selected)}">
        <span>${d.getDate()}</span>
        ${items.length?`<small>${esc(items[0].title)}</small><i>${items.length>1?"+"+(items.length-1):""}</i>`:""}</button>`;
    }).join("");
    const items=onDate(selected);
    $("chosenDate").textContent=selected.toLocaleDateString("zh-CN",{month:"long",day:"numeric",weekday:"long"});
    $("agenda").innerHTML=items.map(item=>{
      const range=item.reminder?hour(item.start):[item.start,item.end].map(t=>
        (stamp(day(t))===stamp(selected)?"":day(t).toLocaleDateString("zh-CN",{month:"numeric",day:"numeric"})+" ")+hour(t)).join(" – ");
      return `<article><div class="eventTime">${range}</div><strong>${esc(item.title)}</strong>
        ${item.notes?`<p class="sub">${esc(item.notes)}</p>`:""}
        <div class="actions">${item.reminder?btn("/schedules/"+item.id+"/edit","编辑提醒"):
          '<button data-edit="'+item.id+'">编辑</button><button class="danger" data-remove="'+item.id+'">删除</button>'}</div></article>`;
    }).join("") || '<p class="sub">当天还没有日程。</p>';
  }
  $("days").onclick=e=>{
    const key=e.target.closest("button")?.dataset.day;
    if (key) {selected=new Date(key+"T12:00");render(state);}
  };
  if (readOnly) return render;
  $("agenda").onclick=e=>{
    const {edit:id,remove}=e.target.dataset;
    const item=state.appointment.find(a=>a.id===(id||remove));
    if (!item) return;
    if (id) edit(item);
    else modal("删除日程", "<p>确认删除「"+esc(item.title)+"」？</p>",
      ()=>api("/appointments/"+item.id+"?version="+item.version,{},"DELETE"),"删除");
  };
  $("newEvent").onclick=()=>edit();
  $("today").onclick=()=>{selected=today();render(state);};
  for(const [id,step] of [["prevMonth",-1],["nextMonth",1]]) {
    $(id).onclick=()=>{selected=new Date(selected.getFullYear(),selected.getMonth()+step,1);render(state);};
  }
  return render;
}
