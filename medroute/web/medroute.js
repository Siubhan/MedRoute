"use strict";
const $ = id => document.getElementById(id);
const state = {mis:"", user:null, selected:null, pending:false, catalog:null, lastRefresh:false, refRequest:0, apptRequest:0, doctorRequest:0, searchDraft:null};
const statuses = {
  DRAFT:"Черновик", AWAITING_BOOKING:"Ожидает записи", BOOKING_PENDING:"Сверка с партнёром",
  SCHEDULED:"Записан", BOOKED:"Записан", CONSULTED:"Приём состоялся", CLOSED:"Закрыто",
  COMPLETED:"Приём состоялся", CANCELLED:"Отменено", NO_SHOW:"Неявка",
  ACTIVE:"Действует", REVOKED:"Отозвано", OPEN:"Открыт"
};
const referralStatuses={DRAFT:"Требуется запись",AWAITING_BOOKING:"Требуется запись",
  BOOKING_PENDING:"Сверка с партнёром",SCHEDULED:"Запись подтверждена",CONSULTED:"Ожидает заключения",
  CLOSED:"Выполнено",CANCELLED:"Отменено"};
const errors = {
  AGREEMENT_NOT_ACTIVE:"Соглашение больше не действует", SERVICE_NOT_ALLOWED:"Услуга недоступна по соглашению",
  SLOT_NOT_EXPOSED:"Слот закрыт для вашей МО", SLOT_UNAVAILABLE:"Нет свободных мест",
  SLOT_IN_PAST:"Время приёма уже прошло", PATIENT_NOT_RESOLVED:"Пациент не сопоставлен",
  APPOINTMENT_ALREADY_BOOKED:"У направления уже есть запись", INVALID_APPOINTMENT_STATE:"Запись нельзя отменить",
  INVALID_REQUEST:"Проверьте заполненные данные",
  IDEMPOTENCY_CONFLICT:"Команда требует сверки", TEMPORARILY_UNAVAILABLE:"МИС партнёра временно недоступна"
};
const nextActions={
  AGREEMENT_NOT_ACTIVE:"Выберите другую МО или попросите администратора проверить соглашение.",
  SERVICE_NOT_ALLOWED:"Попросите администратора сверить разрешение и соответствие услуг.",
  SLOT_NOT_EXPOSED:"Обновите расписание и выберите доступный слот.",
  SLOT_UNAVAILABLE:"Место уже занято. Повторите поиск расписания.",
  SLOT_IN_PAST:"Обновите период поиска и выберите будущее время.",
  PATIENT_NOT_RESOLVED:"Обратитесь к администратору интеграции для проверки сопоставления пациента. Направление остаётся активным.",
  APPOINTMENT_ALREADY_BOOKED:"Обновите состояние направления перед новой попыткой.",
  INVALID_APPOINTMENT_STATE:"Обновите состояние записи. Отмена состоявшегося приёма недоступна."
};
const roleNames={DOCTOR:"Направляющий врач", RECEIVER:"Принимающий врач",
 SCHEDULER:"Расписание", ADMIN:"Администратор", AUDITOR:"Аудитор"};
const partnerAccess={NONE:"Внутренний",ALL_AGREED:"Все допущенные партнёры",ALLOWLIST:"Выбранные МО"};
const fmt=new Intl.DateTimeFormat("ru-RU",{dateStyle:"medium",timeStyle:"short",timeZone:"Europe/Moscow"});
const inputDate=new Intl.DateTimeFormat("sv-SE",{year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",timeZone:"Europe/Moscow"});
const dateLabel=s=>s?fmt.format(new Date(s)):"—";
const dateInput=s=>s?inputDate.format(new Date(s)).replace(" ","T"):"";
const moscowIso=s=>s?s+":00+03:00":null;
function h(tag,attrs={},...children) {
  const x=document.createElement(tag);
  for (const [k,v] of Object.entries(attrs)) {
    if(v===null||v===undefined)continue;
    if(k.startsWith("on")&&typeof v==="function")x.addEventListener(k.slice(2),v);
    else if(k==="class")x.className=v;
    else if(k==="value")x.value=v;
    else if(k==="checked")x.checked=Boolean(v);
    else if(k==="open")x.open=Boolean(v);
    else if(k==="required")x.required=Boolean(v);
    else x.setAttribute(k,String(v));
  }
  for(const child of children.flat(Infinity)) {
    if(child===null||child===undefined||child===false)continue;
    x.append(child instanceof Node?child:document.createTextNode(String(child)));
  }
  return x;
}
function notice(msg="",error=false){$("notice").textContent=msg;$("notice").className=error?"error":"";}
function guarded(fn){
  return async ev=>{
    if(ev)ev.preventDefault();
    let control=ev?.currentTarget;
    if(control?.tagName==="FORM")control=control.querySelector('button[type="submit"]');
    if(control?.tagName==="BUTTON")control.disabled=true;
    notice();
    try{await fn(ev);}catch(err){notice(err.message||"Не удалось выполнить действие",true);}
    finally{if(control?.tagName==="BUTTON")control.disabled=false;}
  };
}
function btn(label,fn,kind="",type="button"){return h("button",{class:"button "+kind,type,onclick:fn?guarded(fn):null},label);}
let nextField=0;
function field(label,input){if(!input.id)input.id="field-"+(++nextField);return h("div",{class:"field"},h("label",{for:input.id},label),input);}
function inp(attrs={}){return h("input",attrs);}
function select(options,value){const s=h("select",{});for(const [v,t] of options)s.append(h("option",{value:v},t));if(value!==undefined)s.value=value;return s;}
function form(content,submit,label){const b=btn(label,null,"","submit");return h("form",{class:"stack",onsubmit:guarded(submit)},content,h("div",{class:"actions"},b));}
function status(s,labels=statuses){return h("span",{class:"status "+s},labels[s]||s);}
function card(...children){return h("section",{class:"card stack"},children);}
function line(...children){return h("div",{class:"line row"},children);}
function heading(title,action){return h("div",{class:"heading"},h("h1",{},title),action);}
function cookie(name){return document.cookie.split("; ").find(x=>x.startsWith(name+"="))?.slice(name.length+1)||"";}
async function api(path,method="GET",body=null){
  const headers={};
  if(body!==null)headers["Content-Type"]="application/json";
  if(method!=="GET")headers["X-CSRF-Token"]=cookie("medroute_csrf_"+state.mis.toLowerCase());
  let res;
  try{res=await fetch(path,{method,headers,credentials:"same-origin",body:body===null?undefined:JSON.stringify(body)});}
  catch{throw Error("Нет связи с МИС");}
  let json={};try{json=await res.json();}catch{}
  if(!res.ok)throw Error(typeof json.detail==="string"?json.detail:errors[json.code]||json.title||"Запрос не выполнен");
  return json;
}
function root(...children){$("root").replaceChildren(...children);}
function login(){
  ++state.doctorRequest;++state.refRequest;state.user=null;state.selected=null;state.pending=false;state.searchDraft=null;$("account").replaceChildren();
  const user=inp({autocomplete:"username",required:true,id:"login"}),pass=inp({type:"password",autocomplete:"current-password",required:true,id:"password"});
  const hint=state.mis==="A"?"Например, a-doctor":"Например, b-receiver или b-scheduler";
  root(h("section",{class:"card login stack"},h("h1",{},"Вход в МИС "+state.mis),
    h("p",{class:"subtle"},hint+". Пароль берётся из локального .env."),
    form([field("Логин",user),field("Пароль",pass)],async()=>{
      state.user=await api("/local/login","POST",{login:user.value,password:pass.value});pass.value="";await home();
    },"Войти")));
}
async function home(){
  $("account").replaceChildren(h("div",{},h("strong",{},state.user.orgCode)," · "+roleNames[state.user.role]),
     btn("Выйти",async()=>{await api("/local/logout","POST",{});login();},"ghost"));
  state.selected=null;state.pending=false;
  if(state.user.role==="DOCTOR"){state.refScope="active";state.refOffset=0;await doctor();}
  else if(state.user.role==="RECEIVER")await receiving();
  else if(state.user.role==="SCHEDULER")await schedule();
  else if(state.user.role==="ADMIN")await admin();
  else if(state.user.role==="AUDITOR")await auditor();
}
function doctorTabs(active){
  return h("nav",{class:"actions","aria-label":"Рабочее место врача"},
    btn("Направления",()=>{state.selected=null;return doctor(null,"active",0);},active==="ref"?"":"secondary"),
    btn("Записи",()=>doctorAppointments("all",0),active==="appt"?"":"secondary"));
}
function scopeButtons(options,active,change){
  return h("div",{class:"actions filter-row"},options.map(([value,label])=>{
    const button=btn(label,()=>change(value),value===active?"":"secondary");
    button.setAttribute("aria-pressed",String(value===active));return button;
  }));
}
function pager(offset,next,change){
  return h("div",{class:"actions"},offset>0?btn("Назад",()=>change(Math.max(0,offset-50)),"secondary"):null,
    next!==null?btn("Далее",()=>change(next),"secondary"):null);
}
async function doctor(selected,scope=state.refScope||"active",offset=state.refOffset||0){
  const ticket=++state.doctorRequest;++state.refRequest;
  const [catalog,{items:refs,nextOffset}]=await Promise.all([
    api("/local/catalog"),api("/local/referrals?"+new URLSearchParams({scope,limit:50,offset}))]);
  if(ticket!==state.doctorRequest)return;
  state.refScope=scope;state.refOffset=offset;state.catalog=catalog;
  const patient=select(state.catalog.patients.map(p=>[p.id,p.name]));
  const service=select(state.catalog.services.map(s=>[s.id,s.name]));
  const reason=h("textarea",{required:true,maxlength:4000,placeholder:"Цель направления"});
  const createForm=h("details",{open:refs.length===0&&scope==="active"},h("summary",{},"Новое направление"),
       form([field("Пациент",patient),field("Услуга",service),field("Обоснование",reason)],async()=>{
          const r=await api("/local/referrals","POST",{patientId:patient.value,serviceId:service.value,reason:reason.value});
          await doctor(r.id,"active",0);
       },"Создать направление"));
  const list=h("div",{class:"list",id:"ref-list"});
  for(const ref of refs){
    list.append(h("button",{class:"list-btn"+((selected||state.selected)===ref.id?" selected":""),type:"button",
      "data-ref-id":ref.id,onclick:guarded(()=>showReferral(ref.id))},h("strong",{},ref.patient),
      h("div",{class:"row"},h("span",{class:"subtle"},ref.service),status(ref.status,referralStatuses))));
  }
  if(!refs.length)list.append(h("p",{class:"subtle"},"Нет направлений в этом списке."));
  const choose=(value,page=0)=>{state.selected=null;return doctor(null,value,page);};
  root(heading("Направления",btn("Обновить",()=>doctor(state.selected),"secondary")),doctorTabs("ref"),
       h("div",{class:"split workspace-tabs"},
       card(h("h2",{},"Мои направления"),createForm,scopeButtons([["active","Активные"],["to_book","Требуется запись"],["history","История"]],scope,choose),
         list,pager(offset,nextOffset,page=>choose(scope,page))),
       h("div",{id:"ref-detail",class:"card stack"},h("p",{class:"subtle"},"Выберите направление или создайте новое."))));
  if(selected||state.selected||refs[0])await showReferral(selected||state.selected||refs[0].id);
}
async function doctorAppointments(scope="all",offset=0){
  const ticket=++state.doctorRequest;++state.refRequest;
  const {items,nextOffset}=await api("/local/outgoing-appointments?"+new URLSearchParams({scope,limit:50,offset}));
  if(ticket!==state.doctorRequest)return;
  state.selected=null;state.pending=false;
  const list=h("div",{class:"list",id:"outgoing-appointments"});
  for(const a of items){
    list.append(h("div",{class:"line appointment-row","data-outgoing-appt-id":a.appointmentId},
      h("div",{class:"stack compact"},h("strong",{},a.patient),h("span",{},a.service),
        h("span",{class:"subtle"},a.provider+" · "+dateLabel(a.startsAt)+" – "+dateLabel(a.endsAt))),
      h("div",{class:"stack compact"},h("div",{},status(a.status)),h("div",{class:"subtle"},"Направление: "+(referralStatuses[a.referralStatus]||a.referralStatus))),
      btn("Открыть направление",()=>doctor(a.referralId,["CLOSED","CANCELLED"].includes(a.referralStatus)?"history":"active",0),"secondary")));
  }
  if(!items.length)list.append(h("p",{class:"subtle"},"В этом списке нет записей."));
  root(heading("Записи",btn("Обновить",()=>doctorAppointments(scope,offset),"secondary")),doctorTabs("appt"),
    h("section",{class:"card stack workspace-tabs"},h("h2",{},"Записи по направлениям"),
      scopeButtons([["all","Все"],["active","Активные"],["history","История"]],scope,s=>doctorAppointments(s,0)),
      list,pager(offset,nextOffset,p=>doctorAppointments(scope,p))));
}
async function showReferral(id){
  const ticket=++state.refRequest;
  const ref=await api("/local/referrals/"+id);
  if(ticket!==state.refRequest)return;
  state.selected=id;state.pending=ref.pending;
  // Не пересоздаём список при открытии; обновляем только выделение.
  const list=$("ref-list");if(list){for(const [i,el] of [...list.querySelectorAll("button")].entries())el.classList.toggle("selected",el.dataset.refId===id);}
  const out=$("ref-detail");if(!out)return;
  out.replaceChildren(h("div",{class:"row"},h("h2",{},"Направление"),status(ref.status,referralStatuses)),
     h("h3",{},ref.patient),h("div",{class:"subtle"},ref.service),h("p",{class:"textbody"},ref.reason));
  if(ref.lastError)out.append(h("div",{class:"feedback error","role":"status"},
    h("strong",{},"Последний отказ: "+(errors[ref.lastError]||"Операция не подтверждена")),
    h("p",{},nextActions[ref.lastError]||"Обновите состояние направления перед повторной попыткой.")));
  if(ref.appointments.length){
    out.append(h("h3",{},"Записи по направлению"));
    for(const a of ref.appointments)out.append(line(h("div",{},h("strong",{},dateLabel(a.startsAt)),h("div",{class:"subtle"},a.providerOrgCode+" · до "+dateLabel(a.endsAt))),status(a.status)));
  }
  else out.append(h("p",{class:"subtle"},"По этому направлению ещё нет записей."));
  if(ref.pending){
    const waiting=ref.pendingAction==="CANCEL_BOOKING"?"отмены записи":ref.pendingAction==="CANCEL_REFERRAL"?"отмены направления":"записи";
    out.append(h("div",{class:"feedback pending","role":"status"},h("strong",{},"Ожидается подтверждение "+waiting),
      h("p",{},"Команда сохранена. Повторная команда не нужна: система сверяет результат с МИС партнёра.")),
      btn("Сверить состояние",async()=>{await api("/local/referrals/"+id+"/reconcile","POST",{});await doctor(id);},"secondary"));
  } else if(["DRAFT","AWAITING_BOOKING"].includes(ref.status)){
    const mapped=state.catalog.mappings.filter(m=>m.serviceId===ref.serviceId).map(m=>m.targetOrgCode);
    const partners=state.catalog.partners.filter(p=>mapped.includes(p.code));
    const draft=state.searchDraft?.id===id?state.searchDraft:null;
    const partner=select(partners.map(p=>[p.code,p.name]),draft&&partners.some(p=>p.code===draft.partner)?draft.partner:undefined);
    const begin=inp({type:"date",required:true,value:draft?.from||dateInput(new Date()).slice(0,10)});
    const end=inp({type:"date",required:true,value:draft?.to||dateInput(new Date(Date.now()+7*86400000)).slice(0,10)});
    const slots=h("div",{class:"stack",id:"slot-results"});
    const remember=()=>{state.searchDraft={id,partner:partner.value,from:begin.value,to:end.value};};
    let generation=0,booking=false;
    const current=token=>ticket===state.refRequest&&generation===token&&out.isConnected;
    const clear=()=>{++generation;remember();slots.replaceChildren();};
    for(const input of [partner,begin,end]){input.addEventListener("change",clear);input.addEventListener("input",clear);}
    function disableSearch(value){
      partner.disabled=begin.disabled=end.disabled=value;
      const button=searchForm.querySelector('button[type="submit"]');
      if(button)button.disabled=value;
      for(const b of slots.querySelectorAll("button"))b.disabled=value;
    }
    function unknownBooking(){
      if(state.selected!==id)return;
      if(!out.isConnected){notice("Не удалось обновить направление. Проверьте его состояние.",true);return;}
      slots.replaceChildren(h("div",{class:"feedback pending","role":"alert"},
        h("strong",{},"Не удалось получить подтверждение"),
        h("p",{},"Не отправляйте новую запись, пока не проверено состояние направления.")),
        btn("Проверить состояние",async()=>{await doctor(id);},"secondary"));
    }
    async function reserve(s,captured,token){
      if(booking||!current(token))return;
      booking=true;remember();disableSearch(true);
      try{
        await api("/local/referrals/"+id+"/book","POST",{targetOrgCode:captured,slotId:s.slotId,
          serviceId:s.serviceId,agreementId:s.agreementIds[0]});
      }catch(error){
        // Ответ мог потеряться после принятия команды. Сначала перечитываем сохранённое состояние.
        if(ticket!==state.refRequest)return;
        try{
          const actual=await api("/local/referrals/"+id);
          await doctor(id);
          if(!actual.pending&&actual.status!=="SCHEDULED")notice(error.message,true);
        }catch{unknownBooking();}
        return;
      }
      if(ticket!==state.refRequest)return;
      try{await doctor(id);}catch{unknownBooking();}
    }
    async function search(){
      if(booking)return;
      remember();
      const captured=partner.value,from=begin.value,to=end.value;
      const token=++generation;
      const query=new URLSearchParams({targetOrgCode:captured,from:from+"T00:00:00+03:00",to:to+"T00:00:00+03:00",limit:"50"});
      async function load(cursor){
        if(!current(token)||booking)return;
        const params=new URLSearchParams(query);
        if(cursor)params.set("cursor",cursor);
        slots.replaceChildren(h("span",{class:"subtle"},"Загружаем расписание…"));
        try{
          const data=await api("/local/referrals/"+id+"/slots?"+params);
          if(!current(token)||booking)return;
          slots.replaceChildren();
          for(const s of data.items){
            const row=line(h("div",{},h("strong",{},dateLabel(s.startsAt)),
              h("div",{class:"subtle"},"Мест: "+s.freePlaces+" · "+captured)),
              btn("Записать",()=>reserve(s,captured,token)));
            row.dataset.slotId=s.slotId;slots.append(row);
          }
          if(!data.items.length)slots.append(h("p",{class:"subtle"},"Свободного времени нет. Измените период или МО."));
          if(data.nextCursor)slots.append(btn("Следующая страница",()=>load(data.nextCursor),"secondary"));
        }catch(error){
          if(!current(token))return;
          slots.replaceChildren(h("div",{class:"feedback error","role":"alert"},
            h("strong",{},"Не удалось загрузить расписание"),h("p",{},error.message)),
            btn("Повторить поиск",search,"secondary"));
        }
      }
      await load();
    }
    const searchForm=form([field("МО-партнёр",partner),h("div",{class:"grid"},field("С",begin),field("До (не включая)",end))],search,"Найти свободные слоты");
    if(!partners.length)out.append(h("h3",{},"Партнёрское расписание"),
      h("p",{class:"subtle"},"Нет сопоставленных услуг партнёров. Обратитесь к администратору интеграции."));
    else out.append(h("h3",{},"Партнёрское расписание"),searchForm,slots);
  }
  if(!ref.pending&&["DRAFT","AWAITING_BOOKING","SCHEDULED"].includes(ref.status)){
    let cancellationBusy=false;
    function cancellation(intent,title,description){
      const reason=inp({required:true,maxlength:1000,placeholder:"Причина"});
      return h("details",{},h("summary",{},title),h("p",{class:"subtle"},description),
        form([field("Причина",reason)],async()=>{
          if(cancellationBusy)return;
          cancellationBusy=true;
          for(const control of out.querySelectorAll("form button, form input, form select"))control.disabled=true;
          try{
            await api("/local/referrals/"+id+"/cancel","POST",{intent,reason:reason.value});
            await doctor(id);
          }catch(error){
            if(!out.isConnected||state.selected!==id)return;
            try{
              const actual=await api("/local/referrals/"+id);
              await doctor(id);
              if(!actual.pending&&!["AWAITING_BOOKING","CANCELLED"].includes(actual.status))notice(error.message,true);
            }catch{
              if(!out.isConnected||state.selected!==id)return;
              out.replaceChildren(h("div",{class:"feedback pending","role":"alert"},h("strong",{},"Результат отмены неизвестен"),
                h("p",{},"Проверьте состояние направления до повторной команды.")),
                btn("Проверить состояние",async()=>{await doctor(id);},"secondary"));
            }
          }
        },title));
    }
    if(ref.status==="SCHEDULED")out.append(cancellation("CANCEL_BOOKING","Отменить запись",
      "Слот освободится. Направление останется активным, пациента можно записать повторно."));
    out.append(cancellation("CANCEL_REFERRAL","Отменить направление",
      ref.status==="SCHEDULED"?"Активная запись также будет отменена. Для повторного обращения потребуется новое направление.":"Направление будет закрыто без записи. Для повторного обращения потребуется новое направление."));
  }
  const docs=(await api("/local/referrals/"+id+"/conclusions")).items;
  if(ticket!==state.refRequest)return;
  if(docs.length){out.append(h("h3",{},"Заключения"));for(const d of [...docs].reverse()){
    out.append(h("details",{open:d.version===docs[docs.length-1].version},h("summary",{},"Версия "+d.version+" · "+dateLabel(d.createdAt)),
      h("p",{class:"textbody"},d.text),d.changeReason?h("p",{class:"subtle"},"Причина исправления: "+d.changeReason):null));
  }}
}
async function receiving(selected){
  const appointments=(await api("/local/appointments")).items;
  const list=h("div",{class:"list"});
  for(const a of appointments)list.append(h("button",{class:"list-btn",type:"button","data-appt-id":a.id,onclick:guarded(()=>showAppointment(a.id))},
    h("strong",{},a.patient),h("div",{class:"row"},h("span",{class:"subtle"},dateLabel(a.startsAt)),status(a.status))));
  if(!appointments.length)list.append(h("p",{class:"subtle"},"Назначенных приёмов пока нет."));
  root(heading("Назначенные приёмы",btn("Обновить",()=>receiving(state.selected),"secondary")),
    h("div",{class:"split"},card(h("h2",{},"Приёмы"),list),h("div",{class:"card stack",id:"appt-detail"},h("p",{class:"subtle"},"Выберите приём."))));
  if(selected||appointments[0])await showAppointment(selected||appointments[0].id);
}
async function showAppointment(id){
  const ticket=++state.apptRequest;
  const a=await api("/local/appointments/"+id);if(ticket!==state.apptRequest)return;state.selected=id;
  const out=$("appt-detail");
  out.replaceChildren(h("div",{class:"row"},h("h2",{},a.patient),status(a.status)),h("p",{class:"subtle"},dateLabel(a.startsAt)+" · "+(a.partner?"Межучрежденческое направление":"Внутренний приём")),h("p",{class:"textbody"},a.reason||""));
  if(a.status==="BOOKED")out.append(h("div",{class:"actions"},btn("Приём состоялся",async()=>{await api("/local/appointments/"+id+"/outcome","POST",{status:"COMPLETED"});await receiving(id);}),
      btn("Неявка",async()=>{await api("/local/appointments/"+id+"/outcome","POST",{status:"NO_SHOW"});await receiving(id);},"secondary")));
  if(a.versions.length){
    out.append(h("h3",{},"Заключения"));
    for(const v of [...a.versions].reverse())out.append(h("details",{open:v.version===a.versions.length},h("summary",{},"Версия "+v.version+" · "+dateLabel(v.createdAt)),h("p",{class:"textbody"},v.text),v.changeReason?h("p",{class:"subtle"},"Причина: "+v.changeReason):null));
  }
  if(a.status==="COMPLETED"){
    const txt=h("textarea",{required:true,maxlength:40000,value:a.versions.at(-1)?.text||"",placeholder:"Заключение"});
    txt.value=a.versions.at(-1)?.text||"";
    const change=inp({required:a.versions.length>0,maxlength:1000,placeholder:"Причина исправления"});
    out.append(h("h3",{},a.versions.length?"Новая версия заключения":"Заключение"),
      form([field("Текст",txt),a.versions.length?field("Причина исправления",change):null],async()=>{
        const body={text:txt.value};if(change.value)body.changeReason=change.value;
        await api("/local/appointments/"+id+"/conclusions","POST",body);await receiving(id);
      },a.versions.length?"Сохранить новую версию":"Сохранить заключение"));
  }
}
function checks(options,selected=[]){
  const inputs=options.map(([id,label])=>({id,input:inp({type:"checkbox",checked:selected.includes(id)}),label}));
  return {node:h("div",{class:"checks"},inputs.map(i=>h("label",{},i.input,i.label))),values:()=>inputs.filter(i=>i.input.checked).map(i=>i.id)};
}
function agreementForm(data,current){
  const sender=select(data.partners.map(p=>[p.code,p.name]),current?.senderOrgCode);
  const st=select([["ACTIVE","Действует"],["DRAFT","Черновик"],["REVOKED","Отозвано"]],current?.status||"ACTIVE");
  const begin=inp({type:"datetime-local",required:true,value:dateInput(current?.validFrom||new Date())});
  const end=inp({type:"datetime-local",value:dateInput(current?.validUntil)});
  const services=checks(data.services.map(s=>[s.id,s.name]),current?.serviceIds||data.services.map(s=>s.id));
  return form([current?null:field("МО, которая направляет пациента",sender),
      h("div",{class:"grid"},field("Состояние",st),field("Начало действия",begin),field("Окончание (если есть)",end)),
      h("div",{class:"stack"},h("h3",{},"Разрешённые услуги"),services.node)],async()=>{
    const payload={status:st.value,validFrom:moscowIso(begin.value),validUntil:moscowIso(end.value),serviceIds:services.values()};
    if(!current)payload.senderOrgCode=sender.value;
    await api("/local/admin/agreements"+(current?"/"+current.id:""),current?"PUT":"POST",payload);
    await admin();
  },current?"Сохранить":"Создать соглашение");
}
function adminTabs(active){
  return h("nav",{class:"actions","aria-label":"Настройки интеграции"},
    btn("Договорённости",admin,active==="agreements"?"":"secondary"),
    btn("Сопоставление услуг",()=>serviceMappings(),active==="mappings"?"":"secondary"));
}
async function serviceMappings(current=null){
  const data=await api("/local/admin/service-mappings");
  const source=select(data.services.map(s=>[s.id,s.code+" · "+s.name]),current?.serviceId);
  const partner=select(data.partners.map(p=>[p.code,p.name]),current?.targetOrgCode);
  const target=select([["","Сначала загрузите справочник"]]);target.required=true;target.disabled=true;
  const save=btn("Сохранить соответствие",null,"","submit");save.disabled=true;
  const help=h("p",{class:"subtle"},"Выберите МО и загрузите её действующий перечень доступных услуг.");
  let options=[],loadedPartner=null;
  function reset(){
    options=[];loadedPartner=null;target.replaceChildren(h("option",{value:""},"Сначала загрузите справочник"));
    target.disabled=true;save.disabled=true;pagerArea.replaceChildren();
    help.textContent="Выберите МО и загрузите её действующий перечень доступных услуг.";
  }
  const pagerArea=h("div",{class:"actions"});
  async function load(offset=0){
    const code=partner.value;target.disabled=true;save.disabled=true;
    help.textContent="Загружаем справочник…";
    try{
      const page=await api("/local/admin/partner-services?"+new URLSearchParams({targetOrgCode:code,offset,limit:50}));
      if(partner.value!==code)return;
      options=page.items;loadedPartner=code;
      target.replaceChildren(h("option",{value:""},"Выберите услугу"),
        ...options.map(s=>h("option",{value:s.serviceId},s.code+" · "+s.name)));
      if(current?.targetOrgCode===code&&options.some(s=>s.serviceId===current.externalServiceId))target.value=current.externalServiceId;
      target.disabled=!options.length;save.disabled=!options.length||!target.value||!source.value;
      help.textContent=options.length?"Доступны только услуги по действующим соглашениям.":"Нет доступных услуг по действующим соглашениям.";
      pagerArea.replaceChildren(pager(offset,page.nextOffset,load));
    }catch(error){reset();throw error;}
  }
  partner.addEventListener("change",reset);
  const validate=()=>{save.disabled=target.disabled||!target.value||!source.value||loadedPartner!==partner.value;};
  source.addEventListener("change",validate);target.addEventListener("change",validate);
  const editor=h("form",{class:"stack",onsubmit:guarded(async()=>{
    const chosen=options.find(s=>s.serviceId===target.value);
    if(!chosen||loadedPartner!==partner.value||!source.value)throw Error("Сначала выберите услугу из справочника");
    const existing=data.items.find(m=>m.serviceId===source.value&&m.targetOrgCode===partner.value);
    if(existing&&existing.externalServiceId!==chosen.serviceId&&!window.confirm("Заменить текущее соответствие? Уже созданные записи сохранятся."))return;
    await api("/local/admin/service-mappings","PUT",{serviceId:source.value,targetOrgCode:partner.value,
      externalCode:chosen.code,externalServiceId:chosen.serviceId});
    await serviceMappings();notice("Соответствие сохранено.");
  })},field("Услуга своей МО",source),field("МО-партнёр",partner),
    btn("Загрузить справочник",()=>load(0),"secondary"),help,field("Услуга партнёра",target),pagerArea,
    h("div",{class:"actions"},save));
  const records=card(h("h2",{},"Сохранённые соответствия"),
    h("p",{class:"subtle"},"Соответствие определяет, какую услугу искать у партнёра. Оно не заменяет договорённость и не меняет существующие записи."));
  for(const m of data.items)records.append(line(h("div",{class:"stack compact"},
      h("strong",{},m.code+" · "+m.service),h("span",{class:"subtle"},m.targetOrgName+" → "+m.externalCode),
      h("span",{class:"subtle"},!m.active?"Локальная услуга неактивна":m.externalServiceId?"Идентификатор сопоставлен":"Требуется сверка")),
    h("div",{class:"actions"},m.active?btn("Изменить",()=>serviceMappings(m),"secondary"):null,
      btn("Отключить",async()=>{
        if(!window.confirm("Отключить соответствие? Новая запись по нему станет недоступна, существующие записи сохранятся."))return;
        await api("/local/admin/service-mappings/"+m.serviceId+"/"+encodeURIComponent(m.targetOrgCode),"DELETE");
        await serviceMappings();notice("Соответствие отключено.");
      },"danger"))));
  if(!data.items.length)records.append(h("p",{class:"subtle"},"Соответствий пока нет."));
  root(heading("Сопоставление услуг",btn("Обновить",()=>serviceMappings(),"secondary")),adminTabs("mappings"),
    h("div",{class:"split workspace-tabs"},card(h("h2",{},current?"Изменить соответствие":"Новое соответствие"),editor),records));
  if(current)await load(0);
}
async function admin(){
  const data=await api("/local/admin/agreements");
  const content=card(h("h2",{},"Разрешения на партнёрскую запись"),
     h("details",{},h("summary",{},"Новое соглашение"),agreementForm(data,null)));
  for(const a of data.items)content.append(h("details",{},h("summary",{},a.senderOrgCode+" → "+state.user.orgCode+" · "+statuses[a.status]),
    h("p",{class:"subtle"},dateLabel(a.validFrom)+" — "+(a.validUntil?dateLabel(a.validUntil):"бессрочно")),agreementForm(data,a)));
  root(heading("Договорённости",btn("Обновить",admin,"secondary")),adminTabs("agreements"),h("div",{class:"workspace-tabs"},content));
}
function slotForm(data,current){
  const access=select(Object.entries(partnerAccess),current?.partnerAccess||"NONE");
  const st=select([["OPEN","Открыт"],["CLOSED","Закрыт"]],current?.status||"OPEN");
  const capacity=inp({type:"number",required:true,min:1,max:100,value:current?.capacity||1});
  const service=select(data.services.map(s=>[s.id,s.name]));
  const practitioner=select(data.practitioners.map(p=>[p.id,p.name]));
  const start=inp({type:"datetime-local",required:true,value:dateInput(new Date(Date.now()+86400000))});
  const end=inp({type:"datetime-local",required:true,value:dateInput(new Date(Date.now()+86400000+1800000))});
  const partners=checks(data.partners.map(p=>[p.code,p.name]),current?.allowedOrgCodes||[]);
  const allow=h("div",{class:"stack"},h("h3",{},"Выбранные партнёры"),partners.node);
  allow.hidden=access.value!=="ALLOWLIST"; access.addEventListener("change",()=>{allow.hidden=access.value!=="ALLOWLIST";});
  return form([current?null:h("div",{class:"grid"},field("Услуга",service),field("Врач",practitioner),field("Начало",start),field("Конец",end)),
    h("div",{class:"grid"},field("Состояние",st),field("Вместимость",capacity),field("Доступ",access)),allow],async()=>{
      const payload={status:st.value,capacity:Number(capacity.value),partnerAccess:access.value,allowedOrgCodes:partners.values()};
      if(!current)Object.assign(payload,{serviceId:service.value,practitionerId:practitioner.value,startsAt:moscowIso(start.value),endsAt:moscowIso(end.value)});
      await api("/local/schedule/slots"+(current?"/"+current.id:""),current?"PUT":"POST",payload);
      await schedule();
    },current?"Сохранить":"Добавить слот");
}
async function schedule(){
  const data=await api("/local/schedule");
  const content=card(h("h2",{},"Слоты"),
    h("details",{},h("summary",{},"Открыть новый слот"),slotForm(data,null)));
  for(const s of data.items)content.append(h("details",{},h("summary",{},dateLabel(s.startsAt)+" · "+s.service+" · "+s.occupied+"/"+s.capacity),
    h("p",{class:"subtle"},s.practitioner+" · "+partnerAccess[s.partnerAccess]+" · "+statuses[s.status]),slotForm(data,s)));
  const appts=(await api("/local/appointments")).items;
  const assigned=card(h("h2",{},"Запланированные приёмы"),appts.length?appts.map(x=>line(dateLabel(x.startsAt),status(x.status))):h("p",{class:"subtle"},"Нет приёмов"));
  root(heading("Расписание",btn("Обновить",schedule,"secondary")),h("div",{class:"split schedule-split"},content,assigned));
}
async function auditor(){
  const data=await api("/local/audit");
  const cols=["Время","Инициатор","Действие","Объект","Результат","Корреляция"];
  const table=h("table",{},h("thead",{},h("tr",{},cols.map(c=>h("th",{},c)))),h("tbody",{},data.items.map(a=>h("tr",{},
    h("td",{},dateLabel(a.occurredAt)),h("td",{},a.actorOrgCode+" · "+a.actorRef),h("td",{},a.action),
    h("td",{},a.objectType+" "+(a.objectId||"")),h("td",{},a.outcome),h("td",{},a.correlationId)))));
  root(heading("Аудит",btn("Обновить",auditor,"secondary")),card(h("div",{class:"table-wrap"},table)));
}
async function init(){
  try{const health=await api("/healthz");state.mis=health.mis;$("mis").textContent="МИС "+state.mis;
    try{state.user=await api("/local/me");await home();}catch{login();}
  }catch(e){notice(e.message,true);}
}
init();
setInterval(async()=>{
  if(state.user?.role!=="DOCTOR"||!state.pending||!state.selected||state.lastRefresh||document.hidden)return;
  state.lastRefresh=true;
  try{const r=await api("/local/referrals/"+state.selected);if(!r.pending)await doctor(state.selected);}
  catch{}finally{state.lastRefresh=false;}
},4000);
