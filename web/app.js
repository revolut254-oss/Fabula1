"use strict";
const $=id=>document.getElementById(id);
const token=document.querySelector('meta[name="fabula-token"]').content;
const statusNames={queued:"В очереди",ocr:"Распознавание",fabula:"Фабула",assembly:"Сборка",ready:"Готово",error:"Ошибка"};
const formNames={gvsu_web:"Интернет-приёмная ГВСУ",sk_web:"Web-форма СК",president_admin:"Управление Президента РФ"};
const phaseNames={uploading:"Загрузка",running:"Обработка",finished:"Завершён",interrupted:"Прерван"};
const sourceNames={partial_ai:"Нейросеть · частично",mixed:"Нейросеть + выдержка",excerpt:"Выдержка из текста",draft_fabula:"Нейросеть",original_topic:"Исходная тема",empty:"Фабула отсутствует",operator:"Ранее введена вручную"};
function sourceNode(d){
  const source=d.annotation_source;
  return el("span","fabula-origin "+(source==="draft_fabula"?"origin-ai":["original_topic","partial_ai","mixed","excerpt"].includes(source)?"origin-topic":source==="empty"?"origin-empty":""),sourceNames[source]||"Источник не указан")
}
const fieldNames={surname:"Фамилия",given_name:"Имя",patronymic:"Отчество",email:"E-mail",phone:"Телефон",address:"Почтовый адрес",residence_region:"Регион проживания",postcode:"Индекс",appeal_id:"Исходный номер обращения",source_date:"Исходная дата",organization:"Организация",occupation:"Род занятий"};
let batches=[],batch=null,selected=null,detail=null,filter="all",query="",page=0,tab="fabula",view="main";
let pending=[],pendingLabel="",uploading=false,refreshing=false,lastDetailKey="";
const pageSize=8;
let config={no_fabula:false,no_stamp:false,keep_alive:false};
const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
const apiPath=(suffix="")=>"/api/batches/"+encodeURIComponent(batch.id)+suffix;
const docPath=(suffix="")=>apiPath("/docs/"+encodeURIComponent(selected)+suffix);
const fileUrl=path=>path+"?token="+encodeURIComponent(token);
async function api(url,opts={}){
  const init={method:opts.method||"GET",headers:{"X-Fabula-Token":token},cache:"no-store"};
  if(opts.raw!==undefined)init.body=opts.raw;
  else if(opts.body!==undefined){init.headers["Content-Type"]="application/json";init.body=JSON.stringify(opts.body)}
  const response=await fetch(url,init);
  let data;
  try{data=await response.json()}catch{throw Error("Некорректный ответ локальной программы.")}
  if(!response.ok)throw Error(data.error||"Ошибка локального приложения.");
  return data;
}
function notify(text){
  $("toast").textContent=text;$("toast").hidden=false;
  clearTimeout(notify.timeout);notify.timeout=setTimeout(()=>$("toast").hidden=true,6500)
}
function statusNode(status){
  const cls=status==="ready"?"ready":status==="error"?"error":status==="queued"?"queued":"running";
  const n=el("span","status "+cls);n.append(el("i","dot"),document.createTextNode(statusNames[status]||status));return n;
}
function docs(){return batch?.docs||[]}
function getDoc(){return docs().find(d=>d.id===selected)}
function doneCount(){return docs().filter(d=>["ready","error"].includes(d.status)).length}
function goodCount(){return docs().filter(d=>["ready"].includes(d.status)).length}
function busy(){return uploading||batches.some(b=>["running","uploading"].includes(b.phase))||["running","uploading"].includes(batch?.phase)}
function dateText(value){try{return new Date(value).toLocaleString("ru-RU",{dateStyle:"short",timeStyle:"short"})}catch{return value||""}}
function fmtSize(x){return x>=1024**3?(x/1024**3).toFixed(2)+" ГБ":(x/1024**2).toFixed(1)+" МБ"}
function renderSummary(){
  const all=docs().length;
  $("metric-total").textContent=all;
  $("metric-ready").textContent=goodCount();
  $("metric-pending").textContent=all-doneCount();
  $("metric-error").textContent=docs().filter(d=>d.status==="error").length;
  const pct=all?Math.round(doneCount()/all*100):0;
  $("pct").textContent=pct+"%";$("progress").firstElementChild.style.width=pct+"%";$("progress").setAttribute("aria-valuenow",pct);
  $("progress-label").textContent=all?"Обработано "+doneCount()+"/"+all:"Обработано";
  if(!uploading){
    $("subtitle").textContent=batch?batch.label+" · "+dateText(batch.created):"Загрузите PDF или папку с комплектами.";
    $("folder-status").textContent=batch?.message||"";
  }
  $("export").disabled=!batch||!goodCount()||["running","uploading"].includes(batch.phase);
  $("pick-folder").disabled=busy();$("pick-files").disabled=busy();$("empty-pick").disabled=busy();
  $("new-batch").hidden=!batch||busy();
  $("delete-batch").hidden=!batch||batch.phase==="running"||uploading;
  $("start").disabled=!pending.length||busy();
  $("delete-batch").textContent=batch?.phase==="uploading"?"Удалить незапущенный пакет":"Удалить пакет";
}
function filtered(){
  return docs().filter(d=>(filter==="all"||d.status===filter||filter==="pending"&&!["ready","error"].includes(d.status))&&(!query||[d.id,d.name,d.annotation,sourceNames[d.annotation_source]||"",formNames[d.format]||""].join(" ").toLowerCase().includes(query.toLowerCase())));
}
function renderTable(){
  const list=filtered(),pages=Math.max(1,Math.ceil(list.length/pageSize));page=Math.max(0,Math.min(page,pages-1));
  const visible=list.slice(page*pageSize,(page+1)*pageSize),rows=$("rows");rows.replaceChildren();
  $("empty").hidden=docs().length>0;
  if(!visible.length&&docs().length){
    const tr=el("tr"),td=el("td","placeholder","Нет обращений с выбранным фильтром.");td.colSpan=4;td.style.textAlign="center";td.style.padding="32px";tr.append(td);rows.append(tr);
  }
  for(const d of visible){
    const tr=el("tr",d.id===selected?"selected":"");tr.tabIndex=0;tr.dataset.id=d.id;
    const id=el("td","id",d.name);id.title=d.name;
    const topic=el("td","topic",d.annotation||(d.status==="ready"?"Фабула отсутствует":d.status==="error"?d.error:d.filename));topic.title=d.annotation||d.error||d.filename;
    if(d.status==="ready"){const sub=el("small","origin-line");sub.append(sourceNode(d));topic.append(sub)}
    const status=el("td");status.append(statusNode(d.status));
    tr.append(id,topic,el("td","pages",d.pages===null?"—":String(d.pages)),status);rows.append(tr);
  }
  $("list-count").textContent=list.length+" записей";
  $("range").textContent=list.length?((page*pageSize+1)+"–"+Math.min((page+1)*pageSize,list.length)+" из "+list.length):"0 записей";
  $("page-count").textContent=(page+1)+" / "+pages;$("prev").disabled=page===0;$("next").disabled=page+1>=pages;
}
function canView(d){return d?.status==="ready"}
function makePdfLink(){
  const link=el("a","","Открыть итоговый PDF ↗");link.href=fileUrl(docPath("/pdf"));link.target="_blank";link.rel="noopener noreferrer";return link
}
function warningsNode(values){
  const uniq=[...new Set((values||[]).filter(Boolean))];if(!uniq.length)return null;
  const node=el("details","warnings");node.open=false;node.append(el("summary","","Предупреждения · "+uniq.length));
  const ul=el("ul");for(const w of uniq)ul.append(el("li","",w));node.append(ul);return node
}
function renderDetail(){
  const d=getDoc(),root=$("detail-content");$("detail-status").replaceChildren();
  $("detail-id").textContent=d?d.name:"—";$("detail-id").title=d?.name||"";
  $("detail-pages").textContent=d?.pages?d.pages+" лист.":"— лист.";
  $("detail-format").textContent=formNames[d?.format]||"Не определено";
  document.querySelectorAll(".tabs button").forEach(b=>b.classList.toggle("active",b.dataset.tab===tab));
  if(!d){root.replaceChildren(el("p","placeholder","Выберите обращение в реестре, чтобы посмотреть фабулу и реквизиты."));return}
  $("detail-status").append(statusNode(d.status));
  if(!canView(d)){
    root.replaceChildren(el("p","placeholder",d.error||"Документ "+(statusNames[d.status]||"обрабатывается").toLowerCase()+". После обработки здесь появится фабула."));return
  }
  if(!detail||detail.id!==d.id){root.replaceChildren(el("p","placeholder","Загрузка реквизитов…"));return}
  root.replaceChildren();
  const links=el("div","detail-links");links.append(makePdfLink());root.append(links);
  if(tab==="fabula"){
    const label=el("div","field-label",d.annotation_source==="original_topic"?"Тема в XML":"Фабула в XML");label.append(sourceNode(d));
    root.append(label,el("p","annotation-text",d.annotation||"Аннотация не сформирована."));
    if(detail.original_topic&&detail.original_topic!==d.annotation){root.append(el("p","setting-hint","Исходная тема: "+detail.original_topic))}
    if(d.annotation_source==="original_topic"){root.append(el("p","setting-hint","Фабула нейросети не использована. В XML сохранена исходная тема обращения."))}
    if(d.annotation_source==="empty"){root.append(el("p","setting-hint","Не удалось сформировать фабулу или извлечь тему обращения."))}
    if(["partial_ai","mixed","excerpt"].includes(d.annotation_source))root.append(el("p","setting-hint",d.annotation_source==="excerpt"?"В XML записана дословная выдержка из распознанного текста. Она может отражать только часть обращения.":"Часть вопросов не прошла проверку. В XML сохранены доступные сведения."));
    const wn=warningsNode(detail.warnings);if(wn)root.append(wn);
  }else if(tab==="source"){
    root.append(el("p","source-text",detail.body||"Текст обращения не удалось надёжно отделить от анкеты или приложений. Исходный PDF доступен по ссылке выше."));
    if(detail.body)root.append(el("p","setting-hint","Распознанный текст. OCR может искажать сведения."))
  }else{
    const dl=el("dl","field-list");
    for(const [key,name] of Object.entries(fieldNames)){
      const wrap=el("div");wrap.append(el("dt","",name),el("dd","",detail.extracted?.[key]||"Не указано"));dl.append(wrap)
    }
    root.append(dl)
  }
}
async function loadDetail(force=false){
  const d=getDoc();const key=batch&&d?batch.id+":"+d.id+":"+d.status+":"+batch.phase:"";
  if(!force&&key===lastDetailKey){return}
  lastDetailKey=key;
  if(!canView(d)){detail=null;renderDetail();return}
  try{
    const bid=batch.id,id=d.id,result=await api(docPath());
    if(batch?.id!==bid||selected!==id)return;
    detail=result;renderDetail()
  }catch(e){if(selected===d.id){detail=null;$("detail-content").replaceChildren(el("p","placeholder",e.message))}}
}
function render(){renderSummary();renderTable();if(!canView(getDoc()))renderDetail();}
function setFilter(next){filter=next;page=0;document.querySelectorAll(".filter").forEach(b=>b.classList.toggle("active",b.dataset.filter===filter));renderTable()}
async function selectDoc(id){
  selected=id;detail=null;tab="fabula";lastDetailKey="";renderTable();renderDetail();await loadDetail(true)
}
async function openBatch(id){
  try{batch=await api("/api/batches/"+encodeURIComponent(id));selected=batch.docs[0]?.id||null;detail=null;tab="fabula";lastDetailKey="";setFilter("all");setView("main");render();await loadDetail(true)}
  catch(e){notify(e.message)}
}
function renderArchive(){
  $("archive-count").textContent=batches.length+" пакетов";const list=$("archive-list");list.replaceChildren();
  if(!batches.length){list.append(el("p","empty-state","Нет сохранённых пакетов."));return}
  for(const b of batches){
    const row=el("div","archive-row"),main=el("div","archive-main");
    const count=b.docs.filter(d=>["ready"].includes(d.status)).length;
    main.append(el("strong","",b.label),el("small","",dateText(b.created)+" · "+(phaseNames[b.phase]||b.phase)+" · "+b.files+" файлов"));
    const button=el("button","","Открыть");button.onclick=()=>openBatch(b.id);
    row.append(main,el("span","archive-count",count+" / "+b.docs.length+" обработано"),button);list.append(row)
  }
}
function setView(next){
  view=next;
  document.querySelectorAll(".nav button").forEach(b=>b.classList.toggle("active",b.dataset.page===next));
  $("active-view").hidden=next==="archive";$("archive-view").hidden=next!=="archive";
  $("page-title").textContent=next==="fabula"?"Сформированные фабулы":next==="archive"?"Архив обращений":"Обработка обращений";
  $("table-title").textContent=next==="fabula"?"Результаты обработки":"Реестр обращений";
  if(next==="fabula")setFilter("ready");if(next==="main")setFilter("all");
  if(next==="archive")renderArchive();
  renderSummary()
}
async function refresh(){
  if(refreshing)return;refreshing=true;
  try{
    const r=await api("/api/batches");
    batches=r.batches;
    if(batch){
      const updated=batches.find(b=>b.id===batch.id);
      if(updated){batch=updated;if(!selected&&batch.docs.length){selected=batch.docs[0].id;detail=null;lastDetailKey=""}}
      else{batch=null;selected=null;detail=null;}
    }
    if(view==="archive")renderArchive();
    render();await loadDetail();
    $("server-status").classList.remove("offline");$("server-status").replaceChildren(el("i","dot"),document.createTextNode("Локальный контур"))
  }catch(e){
    $("server-status").classList.add("offline");$("server-status").replaceChildren(el("i","dot"),document.createTextNode("Нет связи")); 
  }finally{refreshing=false}
}
function selectFiles(files,isFolder){
  if(busy()){notify("Дождитесь окончания обработки текущего пакета.");return}
  setView("main");pending=[];let rootName="";
  for(const f of files){
    let parts=isFolder?f.webkitRelativePath.split("/"):[f.name];
    if(isFolder)rootName=parts.shift();
    if(parts.some(p=>p.startsWith(".")||p.startsWith("~$")))continue;
    pending.push({file:f,path:parts.join("/")})
  }
  if(!pending.length){notify("Нет подходящих файлов.");return}
  pendingLabel=isFolder?rootName:pending.length===1?pending[0].file.name:"Пакет из "+pending.length+" PDF";
  const nested=pending.some(x=>x.path.includes("/"));
  const other=pending.some(x=>!x.path.toLowerCase().endsWith(".pdf"));
  const main=pending.some(x=>x.path.toLowerCase()==="обращение.pdf");
  $("mode").value=nested?"folders":(other||main&&isFolder&&pending.length>1)?"bundle":"files";
  $("mode").disabled=!isFolder;
  $("selection-title").textContent=pendingLabel;
  $("selection-meta").textContent=pending.length+" файлов · "+fmtSize(pending.reduce((a,x)=>a+x.file.size,0));
  $("selection").hidden=false;$("start").disabled=false;
}
async function start(){
  if(!pending.length||busy())return;
  const selectedFiles=pending.slice(),mode=$("mode").value;
  uploading=true;renderSummary();$("start").disabled=true;$("cancel-select").disabled=true;
  let created=null;
  try{
    created=await api("/api/batches",{method:"POST",body:{label:pendingLabel,mode,...config}});
    batch=created;selected=null;detail=null;lastDetailKey="";setFilter("all");render();renderDetail();
    for(let i=0;i<selectedFiles.length;i++){
      const entry=selectedFiles[i];$("folder-status").textContent="Локальная загрузка "+(i+1)+"/"+selectedFiles.length+" · "+entry.file.name;
      await api("/api/batches/"+created.id+"/files?path="+encodeURIComponent(entry.path),{method:"POST",raw:entry.file});
    }
    batch=await api("/api/batches/"+created.id+"/start",{method:"POST",body:{}});
    pending=[];$("selection").hidden=true;selected=batch.docs[0]?.id||null;lastDetailKey="";
    notify("Обработка запущена.")
  }catch(e){
    notify(e.message);
    if(created){try{await api("/api/batches/"+created.id+"/delete",{method:"POST",body:{}});batch=null;selected=null;detail=null}catch{}}
  }finally{
    uploading=false;$("cancel-select").disabled=false;render();await refresh()
  }
}
async function health(){
  try{
    const h=await api("/api/health");
    $("model-status").textContent=h.model?"QWEN3 · 4B · ONLINE":"QWEN3 · НЕДОСТУПНА";
    $("model-status").classList.toggle("unavailable",!h.model);
    $("health-info").replaceChildren(el("div","", "Ollama / Qwen3: "+(h.model?"доступна":"не найдена или не запущена")),el("div","","OCR rus+eng: "+(h.ocr?"доступен":"проверьте Tesseract")),el("div","","LibreOffice: "+(h.word?"доступен":"не найден (нужен для Word)")));
  }catch(e){$("health-info").textContent="Не удалось проверить компоненты."}
}
$("rows").addEventListener("click",e=>{const tr=e.target.closest("[data-id]");if(tr)selectDoc(tr.dataset.id)});
$("rows").addEventListener("keydown",e=>{if(e.key==="Enter"&&e.target.dataset.id)selectDoc(e.target.dataset.id)});
document.querySelectorAll(".filter").forEach(b=>b.onclick=()=>setFilter(b.dataset.filter));
$("search").oninput=e=>{query=e.target.value.trim();page=0;renderTable()};
$("prev").onclick=()=>{page--;renderTable()};$("next").onclick=()=>{page++;renderTable()};
document.querySelectorAll(".tabs button").forEach(b=>b.onclick=()=>{tab=b.dataset.tab;renderDetail()});
document.querySelectorAll(".nav button").forEach(b=>b.onclick=()=>{if(b.dataset.page==="settings"){$("no-fabula").checked=config.no_fabula;$("no-stamp").checked=config.no_stamp;$("keep-alive").checked=config.keep_alive;$("settings").showModal();health()}else setView(b.dataset.page)});
$("pick-folder").onclick=()=>$("folder").click();$("pick-files").onclick=()=>$("files").click();$("empty-pick").onclick=()=>$("files").click();
$("folder").onchange=e=>{selectFiles(e.target.files,true);$("folder").value=""};
$("files").onchange=e=>{selectFiles(e.target.files,false);$("files").value=""};
$("cancel-select").onclick=()=>{pending=[];$("selection").hidden=true};$("start").onclick=start;
$("new-batch").onclick=()=>{$("files").click()};
$("delete-batch").onclick=async()=>{
  if(!batch||!confirm("Удалить локальную копию пакета и результаты? Исходные файлы в Finder не изменятся."))return;
  try{await api(apiPath("/delete"),{method:"POST",body:{}});batch=null;selected=null;detail=null;lastDetailKey="";notify("Пакет удалён.");await refresh();renderDetail()}
  catch(e){notify(e.message)}
};
$("export").onclick=()=>{
  if(!batch||!goodCount()||["running","uploading"].includes(batch.phase))return;
  const a=el("a");a.href=fileUrl(apiPath("/zip/results"));
  a.download=goodCount()===docs().length?"fabula_results.zip":"fabula_results_PARTIAL.zip";
  document.body.append(a);a.click();a.remove();
  if(goodCount()<docs().length)notify("В ZIP включены "+goodCount()+" готовых комплектов. Обращения с ошибками не включены.");
};
$("close-settings").onclick=()=>$("settings").close();
$("save-settings").onclick=()=>{config={no_fabula:$("no-fabula").checked,no_stamp:$("no-stamp").checked,keep_alive:$("keep-alive").checked};$("settings").close();notify("Настройки сохранены для следующего пакета.")};
window.addEventListener("beforeunload",e=>{if(uploading){e.preventDefault();e.returnValue=""}});
(async()=>{
  await refresh();
  if(!batch&&batches.length){const latest=batches[0];await openBatch(latest.id)}
  health();setInterval(refresh,1400);setInterval(health,25000);
})();
