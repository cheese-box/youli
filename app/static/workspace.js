
const $=id=>document.getElementById(id);
const names={idle:"等待输入",queued:"任务排队中",working:"正在处理",awaiting_approval:"等待你授权",awaiting_user:"等待你补充",needs_configuration:"需要配置模型",error:"执行中断",interrupted:"需要核实后继续",stopped:"任务已停止"};
const toolNames={browser_use:"browser-use 网页执行",update_case:"整理案件信息",search_knowledge:"检索法律与案例",observe_browser:"读取浏览器页面",browser_action:"操作浏览器",send_message:"发送已确认消息"};
const factNames={description:"案件事实",goal:"维权目标",order_number:"订单号",purchase_date:"购买时间",amount:"金额",seller:"商家"};
let selected="",detail=null,settings=null,networkBusy=false,polling=false,signature="";
function el(tag,text,cls){
 const item=document.createElement(tag);
 if(text!==undefined)item.textContent=text;
 if(cls)item.className=cls;
 return item;
}
async function api(path,body){
 const r=await fetch(path,body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
 const d=await r.json();
 if(!r.ok)throw new Error(d.detail?.message||JSON.stringify(d.detail));
 return d;
}
async function action(fn){
 if(networkBusy)return;
 networkBusy=true;$("notice").textContent="";syncControls();
 try{await fn()}catch(e){failure(e)}
 finally{networkBusy=false;syncControls()}
}
function approvalCard(message){
 const data=message.data;
 const approval=detail.approvals.find(a=>a.id===data.request_id);
 const proposal=data.proposal,box=el("div",undefined,"approval");
 box.classList.toggle("pending",detail.pending?.id===data.request_id);
 box.append(el("h3",proposal.access==="orders_readonly"?"授权查单":data.kind==="plan"?"审核本轮方案":proposal.automatic?"按方案自动跟进":"核对发送原文"));
 if(data.kind==="plan"){
  if(proposal.access!=="orders_readonly")box.append(el("p",proposal.summary));
  const facts=Object.entries(proposal.shared_values||{}).map(([k,v])=>(factNames[k]||k)+"："+v).join("\n");
  const dl=el("dl");
  const urls=[...new Set([proposal.target_url,...(proposal.allowed_pages||[])])];
  const orders=proposal.access==="orders_readonly";
  const contact=proposal.access==="market_contact";
  const limits=proposal.autonomous_contact?"批准后有理可向已核实的客服直接发送首条和后续消息，最多 "+proposal.message_limit+" 条。":proposal.message_limit===1?"仅一条，发送前确认原文。":"最多 "+proposal.message_limit+" 条。首次确认原文后，仅自动追问同一商家的进度、材料、时限或办理步骤。";
  const rows=proposal.access==="browser_use"?[
    ["任务入口",proposal.target_url],["维权目标",proposal.goal],
    ["网页执行","browser-use 根据实时页面选择搜索、筛选、点击和翻页步骤。"],
    ["对外沟通",proposal.allow_messages?"允许按方案沟通，最多 "+proposal.message_limit+" 条。":"仅查看与整理，不发送。"],
    ["允许披露",facts||"未指定额外案件字段"],
    ["模型可见","网页内容和操作结果"+(proposal.vision?"，包括截图。":"。")],
    ["本地截图",proposal.capture_evidence?"保存任务完成时的证据页面":"不保存"]
  ]:contact||proposal.access==="market_readonly"?[
   ["本轮目标",proposal.goal],
   ["订单入口",proposal.platform+" · "+proposal.target_url],
   ...(proposal.order_hint?[["匹配条件",proposal.order_hint]]:[]),
   ["允许操作",proposal.scope.join("、")+(contact?"、与核实过的客服沟通。不提交售后。":"。不发消息，不提交表单。")],
   ...(contact?[["发送上限",limits],["允许披露",facts||"未指定额外案件字段"]]:[]),
   ["模型可见",(proposal.page_access?"当前订单列表与详情的完整可见正文、控件，可能包含其他订单、姓名、地址等个人信息，将发送至配置的模型服务":"匹配的商品、订单尾号、日期、金额、状态和可用入口")+(contact?"，以及接待方和最新回复。":"。")],
   ...(proposal.vision?[["视觉分析","订单列表和详情的可见截图也会发送给模型，可能包含个人信息。"]]:[]),
   ["本地截图",proposal.capture_evidence?"保存核对过的订单详情视窗，可能含姓名、地址等个人信息。":"不保存"]
  ]:orders?[
   ["购买平台",proposal.platform],
   ["订单入口",proposal.target_url],
   ["允许操作","本机核对商品名，由你登录和验证。"],
   ["数据范围","候选商品名存入本案，后续分析可能发给模型。不截图、不发消息、不提交售后。"]
  ]:[
   ["本轮目标",proposal.goal],
   ["授权页面",urls.join("\n")],
   ["允许披露",facts||"未指定额外案件字段"],
   ["允许操作","查看页面，使用已配置的导航和搜索控件"],
   ["发送上限",limits],
   ["本地截图",proposal.capture_evidence?"自动保存商品、订单、客服和售后页面，可能含有个人信息":"不保存截图"]
  ];
  for(const [label,value] of rows)dl.append(el("dt",label),el("dd",value));
  box.append(dl);
 }else{
  box.append(el("blockquote",proposal.text));
  const to=el("dl");to.append(el("dt","发送至"),el("dd",[proposal.recipient,proposal.page_url||proposal.target_url].filter(Boolean).join(" · ")));box.append(to);
  if(proposal.routine_followups?.length){
   const scope=el("details");
   scope.append(el("summary","确认后，同一客服有新回复时可自动跟进以下问题"));
   for(const text of proposal.routine_followups)scope.append(el("p",text));
   box.append(scope);
  }
  if(box.classList.contains("pending"))box.append(el("p","确认后将直接发送这条消息，请先核对对象和金额。","warn"));
 }
 if(approval)box.append(el("small","有效至 "+new Date(approval.expires_at*1000).toLocaleString("zh-CN")));
 if(detail.pending?.id===data.request_id){
  const buttons=el("div",undefined,"actions");
  for(const [text,approved,cls]of [[proposal.access==="orders_readonly"?"授权并打开订单页":data.kind==="plan"?"批准本轮方案":"确认发送",true,"primary"],["拒绝并调整",false,""]]){
   const button=el("button",text,cls);button.dataset.approve="true";
   button.onclick=()=>action(async()=>{
    const id=selected;const next=await api(base+"/"+id+"/approvals",{request_id:data.request_id,approved});if(selected!==id)return;detail=next;
    render();await refreshList();
   });
   buttons.append(button);
  }
  box.append(buttons);
 }else box.append(el("small",({approved:"已批准",consumed:"已执行",rejected:"已拒绝",revoked:"本轮授权已结束"})[approval?.status]||"已处理"));
 return box;
}
function sourceDetails(receipt){
 const result=receipt.result,box=el("details",undefined,"operation");
 const summary=el("summary");
 summary.append(icon("down"),el("strong","检索法律与案例"),el("span",receipt.arguments.query));
 box.append(summary);
  const labels=[...(result.object_types||[]),...(result.dispute_types||[])];
  if(labels.length)box.append(el("p",labels.join(" · "),"muted"));
  const laws=new Map((result.laws||[]).map(law=>[law.id,law.title]));
  for(const record of [...(result.laws||[]),...(result.cases||[])]){
   const block=el("div",undefined,"tool-content");
   const meta=record.kind==="law"?
    [record.full_text?"条文原文":"条文要点",record.issuer,record.effective_from]:
    [record.match,...(record.object_types||[]),...(record.dispute_types||[]),record.published_at];
   block.append(el("small",record.kind==="law"?"法律依据":(record.case_kind||"参考案例"),"source-kind"),el("strong",record.title),el("div",meta.filter(Boolean).join(" · "),"muted"),el("p",record.kind==="law"?articleText(record):record.content));
   if(record.outcome)block.append(el("p",(record.case_kind==="调解"?"调解结果":record.case_kind==="监管查处"?"监管处理":"裁判结果")+" · "+record.outcome));
   if(record.applicability)block.append(el("p","核对要点 · "+record.applicability));
   const related=(record.related_laws||[]).map(id=>laws.get(id)).filter(Boolean);
   if(related.length)block.append(el("p","本轮关联规则 · "+related.join("、")));
   const citation=el("div",undefined,"citation");
   if(record.checked_at)citation.append(el("small",record.checked_at+" 核对"));
   if(record.source_url){
    try{
     const url=new URL(record.source_url);
     if(["http:","https:"].includes(url.protocol)){
      const link=el("a",record.source_name||"查看来源","source");
      link.href=url.href;link.target="_blank";link.rel="noopener noreferrer";link.append(icon("arrow"));citation.prepend(link);
     }
    }catch{}
   }
   block.append(citation);box.append(block);
  }
  box.append(el("p",result.limitations||"","muted"));
 return box;
}

const base="/api/agent/conversations",panes={home:"工作台",cases:"我的案件",laws:"法律法规",library:"纠纷案例",work:"案件详情"};
const cache={},drafts=new Map(),filters={};
let view="",tab="stream",list=[],loading=false,epoch=0;
const active=s=>["queued","working"].includes(s);
function pausedObservation(){
 if(detail?.status!=="awaiting_user")return;
 const last=detail.receipts.at(-1);
 if(last&&last.run_id===detail.active_run_id)return last.result;
}
const resumeOrders=()=>pausedObservation()?.resume_orders;
const tone=s=>s==="awaiting_approval"||s==="awaiting_user"?"warn":["interrupted","error","needs_configuration","failed","unknown"].includes(s)?"error":s==="succeeded"?"ok":"";
const date=t=>new Date(t*1000).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false});
function failure(e){const d=document.querySelector("dialog[open]");if(d)$("config-status").textContent=e.message;else $("notice").textContent=e.message||"请求失败，请重试"}
function syncControls(){
 const running=detail?.busy||active(detail?.status), pending=detail?.status==="awaiting_approval";
 $("send").disabled=networkBusy||loading||!!running||pending||!$("input").value.trim()||!!(selected&&!detail);
 $("stop").hidden=!selected||(!running&&!pending&&!detail?.paused_plan);$("stop").disabled=networkBusy;
 $("jump").hidden=!pending;

 const nav=document.querySelector('[data-tab="stream"]');
 nav.classList.toggle("needs-review",pending);
 nav.title=pending?"当前有操作需要你确认":"查看执行过程";
 if($("follow").hidden&&!pending)requestAnimationFrame(sizeInput);
 $("follow").hidden=pending;
 const orders=resumeOrders(),waiting=pausedObservation()?.waiting_reply;
 $("retry").textContent=waiting?"查看回复":orders?"继续核对订单":"重试";
 $("retry").hidden=!selected||(!orders&&!waiting&&!["error","interrupted","needs_configuration","stopped"].includes(detail?.status));
 $("retry").disabled=networkBusy||!!running;$("reload-config").disabled=networkBusy;
 $("status").hidden=pending;
 $("statebar").hidden=!running&&!pending&&!detail?.paused_plan&&$("retry").hidden;
 if(pending)syncJump();
 $("composer").setAttribute("aria-busy",!!running||networkBusy);
 for(const b of document.querySelectorAll("[data-approve]"))b.disabled=networkBusy||detail?.busy;
}
function prompt(text){
 const field=$("input");
 if(field.value.trim()&&field.value!==text)field.setRangeText((field.value.endsWith("\n")?"":"\n")+text,field.value.length,field.value.length,"end");
 else field.value=text;
 field.focus();field.dispatchEvent(new Event("input"));
}
for(const [glyph,title,example] of [
 ["phone","商品质量","手机刚买就出现屏幕故障，商家拒绝退换，我想退货退款。"],
 ["wallet","预付退费","培训课程还没开始，机构拒绝退还预付费用，我该怎么办？"],
 ["parcel","网购售后","我在淘宝买的外套与描述不符，商家要求我承担退货运费。"],
 ["store","虚假宣传","商家承诺的服务没有兑现，我想要求商家履约或退款。"]
]){
 const b=el("button",undefined,"example");b.append(icon(glyph),el("strong",title),el("span",example),icon("arrow"));
 b.onclick=()=>{$("samples").close();prompt(example)};$("prompts").append(b);
}
$("template").onclick=()=>prompt("购买平台：\n购买时间和商品：\n订单金额：\n遇到的问题：\n已有证据和沟通情况：\n希望的处理结果：");
function showState(item){
 const s=el("span",names[item.status]||item.status,"state "+tone(item.status));return s;
}
function caseLink(item,short=false){
 const a=el("a",undefined,short?"recent-link":"case-row");
 a.href="#work/"+item.id;a.title=item.title;
 if(short){a.append(el("span",item.title));if(item.status==="awaiting_approval")a.append(el("small","待授权","warn"));if(item.id===selected)a.classList.add("active")}
 else{
   const title=el("div",undefined,"case-name");
   title.append(el("strong",item.title));
   if(item.facts?.goal)title.append(el("small","诉求 · "+item.facts.goal));
   const when=el("time",date(item.updated_at));when.title=new Date(item.updated_at*1000).toLocaleString("zh-CN");
   a.append(icon("cases"),title,showState(item),when,icon("up"));
 }
 return a;
}
function lists(){
 $("recent").hidden=!list.length;
 $("conversations").replaceChildren(...list.slice(0,7).map(x=>caseLink(x,true)));
 const pending=list.filter(x=>x.status==="awaiting_approval");
 $("pending-count").title=pending.length+" 个案件待授权";
 $("pending-count").hidden=!pending.length;$("pending-count").textContent=pending.length;
 const priority=[...pending,...list.filter(x=>active(x.status))];
 $("overview").hidden=!priority.length;
 $("overview").replaceChildren(...priority.slice(0,2).map(item=>caseLink(item)));
 if(priority.length>2){
   const all=el("a","查看全部进行中的案件");all.href="#cases";$("overview").append(all);
 }
}
async function refreshList(){
 const rows=await api(base);list=rows;lists();
}
function fact(container,label,value){
 const line=el("div",undefined,"fact");line.append(el("small",label),el("div",value));container.append(line);
}
function material(){
 const facts=$("facts"),e=$("evidence"),items=detail.evidence||[];
 facts.replaceChildren();
 e.replaceChildren(el("h3",items.length?"证据材料 · "+items.length+" 张":"证据材料"));
 for(const key of ["goal","description","seller","order_number","amount","purchase_date"]){
   if(detail.facts[key])fact(facts,factNames[key],detail.facts[key]);
 }
 e.hidden=!items.length;
 const groups=new Map();
 for(const entry of items){
   const id=entry.order?.order_number||"";
   if(!groups.has(id))groups.set(id,[]);
   groups.get(id).push(entry);
 }
 for(const [order,group] of groups){
   const section=el("section",undefined,"bundle");
   section.append(el("small",order?"页面订单 · "+order:"未识别订单号"));
   for(const entry of group){
     const a=el("a",undefined,"evidence");
     a.href=base+"/"+detail.id+"/evidence/"+entry.id;a.target="_blank";a.rel="noopener";
     a.title=entry.url+" · "+new Date(entry.captured_at).toLocaleString("zh-CN");
     const img=el("img");img.loading="lazy";img.src=a.href;img.alt="截图";
     const info=el("span");info.append(el("strong",entry.page),el("small",new Date(entry.captured_at).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false})));
     img.onerror=()=>{img.hidden=true;info.append(el("small","截图不可用，请核对文件","error"))};
     a.append(img,info,icon("arrow"));section.append(a);
     if(entry.order&&Object.keys(entry.order).length){
      const d=el("details");d.append(el("summary","核对页面字段"));
      for(const [k,v] of Object.entries(entry.order))fact(d,factNames[k]||({product:"商品",proof:"证据说明"})[k]||k,v);
      section.append(d);
     }
   }
   e.append(section);
 }
}
function readable(text=""){
 const actions={click:"点击",fill:"填写",scroll_up:"向上滚动",scroll_down:"向下滚动",switch_tab:"切换标签页",new_tab:"新建标签页"};
 return text.replace(/^(click|fill|scroll_up|scroll_down|switch_tab|new_tab)\b/,s=>actions[s]).replace("，请重新观察页面","");
}
function replyOf(res){
 if(res?.reply&&res.page_type==="客服会话")return res.reply;
 if(!res?.text||res.page_type!=="客服会话")return "";
 return res.text.split("\n").filter(line=>/^(客服|商家|演示商家)[：:]/.test(line)).at(-1)||"";
}
function stamp(t){
 const value=new Date(t*1000);
 const time=el("time",value.toLocaleTimeString("zh-CN",{hour12:false}));
 time.dateTime=value.toISOString();time.title=value.toLocaleString("zh-CN");
 return time;
}
function timeline(){
 const trace=$("trace"),sources=$("sources");
 trace.replaceChildren(el("h2","执行记录"));sources.replaceChildren(el("h2","法律与案例"));
 const events=detail.receipts.map(r=>({r,at:r.created_at}));
 for(const m of detail.messages){
   if(m.data?.model||["decision","error","approval","text"].includes(m.kind))events.push({m,at:m.created_at});
 }
 if(!events.length)trace.append(el("p","尚未执行。","muted"));
 let previousReply="",previousDate="";
 for(const {r,m,at} of events.sort((a,b)=>a.at-b.at)){
  const day=new Date(at*1000).toLocaleDateString("zh-CN",{dateStyle:"long"});
  if(day!==previousDate){trace.append(el("h3",day,"log-date"));previousDate=day}
  if(m){
    const pending=m.kind==="approval"&&m.data.request_id===detail.pending?.id;
    const row=el("div",undefined,"event "+(pending?"warn":m.kind==="error"?"error":""));
    const info=el("div");
    const labels={activity:"模型决策 · "+m.data.model,error:"执行异常",decision:"授权决定",approval:m.data.kind==="plan"?"执行方案":"消息审核",text:m.role==="user"?"消费诉求":"处理反馈"};
    info.append(el("strong",labels[m.kind]),el("p",m.data.proposal?.summary||m.data.proposal?.text||m.content));
    if(m.kind==="activity"){
      const steps={propose_plan:"提出方案",finish:"汇总结果",ask_user:"等待用户确认"};
      info.append(el("small",steps[m.data.action]||toolNames[m.data.action]||m.data.action));
    }
    if(m.kind==="approval"&&!pending){
      const d=el("details");d.append(el("summary","查看授权内容"),approvalCard(m));
      info.replaceChildren(el("strong",labels.approval),d);
    }
    if(pending){
      const review=el("button","前往审核","ghost");review.onclick=()=>{setTab("stream");$("jump").click()};info.append(review);
    }
    row.append(stamp(m.created_at),info,el("span",pending?"待授权":""));
    trace.append(row);continue;
  }
  const row=el("div",undefined,"event "+tone(r.status));
  const info=el("div"),res=r.result||{};
  info.append(el("strong",res.platform?res.platform+" · 查单":toolNames[r.name]||r.name),el("p",res.platform?res.page_type:readable(res.summary)||"正在执行"));
  if(r.name==="observe_browser"&&res.platform){
    info.append(el("small",res.summary));
    if(res.reply)info.append(el("blockquote",res.reply));
    if(res.candidates?.length)for(const item of res.candidates){
      info.append(el("p",[item.product,item.purchase_date,item.suffix&&"尾号 "+item.suffix].filter(Boolean).join(" · ")));
    }
    if(res.elements?.length)info.append(el("p",res.elements.map(e=>(e.operation==="hover"?"悬停 · ":"")+e.label).join(" · ")));
    if(res.evidence)info.append(el("p","已保存本地截图，可在材料中查看"));

  }
  if(r.name==="observe_browser"&&res.text){
    const reply=replyOf(res);
    if(reply&&reply!==previousReply)info.append(el("blockquote",reply));
    previousReply=reply;
    const excerpt=el("details");excerpt.append(el("summary",res.page_type||"查看页面记录"),el("pre",res.text));
    for(const item of res.elements||[])excerpt.append(el("p",item.ref+" · "+item.label));
    info.append(excerpt);
  }
  if(r.name==="send_message")info.append(el("blockquote",r.arguments.text));
  row.append(stamp(r.created_at),info,el("span",r.status==="succeeded"&&r.name==="browser_action"?(res.feedback?.startsWith("未观察")?"无可见变化":res.feedback?.startsWith("指针无法")?"未命中":"已尝试"):({started:"执行中",succeeded:"已完成",failed:"失败",unknown:"待核实"})[r.status]));trace.append(row);
  if(r.name==="search_knowledge"&&r.status==="succeeded"){
    const d=sourceDetails(r);d.open=true;sources.append(d);
  }
 }
 if(sources.childElementCount===1)sources.append(el("p","本案暂无检索记录","muted"));
}
function render(){
 if(!detail)return;
 const next=JSON.stringify([selected,detail.status,detail.busy,detail.paused_plan?.id,detail.messages.at(-1)?.id,detail.approvals.map(a=>a.status),detail.receipts.map(r=>r.status)]);
 if(next===signature){syncControls();return}
 const feed=$("feed"),bottom=!signature||feed.scrollHeight-feed.scrollTop-feed.clientHeight<110;
 signature=next;
 const offset=feed.scrollTop;
 $("statebar").append($("stop"));feed.replaceChildren();
 document.title=detail.title+" · 有理";
 const last=detail.messages.at(-1);
 const running=active(detail.status);
 const status=$("status");
 status.textContent=running&&last?.kind==="activity"?last.content:
   resumeOrders()?pausedObservation().page_type:
   pausedObservation()?.waiting_reply?"等待客服回复":detail.paused_plan?"补充信息后按原方案继续":names[detail.status]||detail.status;
 status.className="state "+tone(detail.status);
 status.title=status.textContent;
 let prevReply="";
 for(const message of detail.messages){
   // 对话只保留参与者的发言和当前授权，逐步回执在执行记录中读取。
   if(["activity","decision"].includes(message.kind))continue;
   const mine=message.role==="user";
   const box=el("article",undefined,"message "+(mine?"mine":"agent"));
   box.title=new Date(message.created_at*1000).toLocaleString("zh-CN");
   let author=mine?"你":"有理";
   if(message.kind==="approval"){
     if(detail.pending?.id!==message.data.request_id)continue;
     const card=approvalCard(message);
     card.querySelector(".actions").append($("stop"));
     box.append(card);
   }else if(message.kind==="tool_result"){
     const reply=replyOf(message.data.result);
     if(!reply||reply===prevReply)continue;
     prevReply=reply;author="商家";
     box.append(el("div",reply,"bodytext merchant-reply"));
   }else{
     const text=el("div",message.content,"bodytext");
     if(message.kind==="error")text.classList.add("error");
     box.append(text);
   }
   box.setAttribute("aria-label",author);
   feed.append(box);
 }
 material();timeline();syncControls();
 if(bottom&&detail.pending)locateApproval();
 else feed.scrollTop=bottom?feed.scrollHeight:offset;
}
function setTab(name){
 tab=name;$("stage").dataset.tab=name;
 for(const b of document.querySelectorAll("[data-tab]"))b.setAttribute("aria-pressed",b.dataset.tab===name);
 for(const id of ["stream","log","sources"])$(id).hidden=name!==id;
 $("file").hidden=name!=="file";
 if(name==="stream"&&detail?.pending)locateApproval();
}
function syncJump(){
 const feed=$("feed"),card=feed.querySelector(".pending");
 if(!card||!feed.clientHeight)return;
 const view=feed.getBoundingClientRect(),bounds=card.getBoundingClientRect();
 $("jump").hidden=bounds.top<view.bottom&&bounds.bottom>view.top;
}
$("feed").addEventListener("scroll",syncJump);
function locateApproval(){
 const feed=$("feed"),card=feed.querySelector(".pending");
 if(!card||!feed.clientHeight)return;
 // 保留能完整显示的最近步骤，避免滚动后只剩半行标题。
 const origin=feed.scrollTop-feed.getBoundingClientRect().top-12;
 const start=node=>node.getBoundingClientRect().top+origin;
 const top=start(card);
 const minScroll=Math.max(0,top+card.offsetHeight+26-feed.clientHeight);
 let target=top;
 for(let row=card.closest(".message")?.previousElementSibling;row;row=row.previousElementSibling){
   const y=start(row);
   if(y<minScroll)break;
   target=y;
 }
 const extra=target-minScroll;
 feed.style.setProperty("--tail",extra>0&&extra<=64?Math.ceil(extra)+"px":"0px");
 feed.scrollTop=target;syncJump();
}
$("jump").onclick=()=>{
 locateApproval();
 const title=document.querySelector(".pending h3");
 if(title){title.tabIndex=-1;title.focus({preventScroll:true})}
};
new ResizeObserver(()=>{
 if(detail?.pending&&tab==="stream")locateApproval();
}).observe($("feed"));
document.querySelectorAll("[data-tab]").forEach(b=>b.onclick=()=>setTab(b.dataset.tab));
function articleText(record){
 const text=record.content.trimStart();
 return record.article&&text.startsWith(record.article)?text.slice(record.article.length).trimStart():text;
}
function sourceTitle(record){
 const title=el("h3",record.title);
 if(!record.source_url)return title;
 try{
   const url=new URL(record.source_url);
   if(!["http:","https:"].includes(url.protocol))return title;
   const link=el("a",record.title,"source-title");
   link.href=url.href;link.target="_blank";link.rel="noopener noreferrer";
   link.title="在新窗口查看原文"+(record.source_name?" · "+record.source_name:"");
   link.append(icon("arrow"));title.replaceChildren(link);
 }catch{}
 return title;
}
function entry(r,laws){
 const row=el("details",undefined,"entry"),h=el("summary");
 const inner=el("div",undefined,"reading");
 h.setAttribute("aria-label",r.title);
 inner.append(sourceTitle(r));
 if(laws){
   const text=articleText(r);
   h.append(el("small",r.book),el("small",r.article),el("strong",text));
   inner.append(el("small",[r.issuer,r.effective_from].filter(Boolean).join(" · ")),el("p",text));
 }else{
   h.append(el("small",r.kind),el("strong",r.title),el("small",r.published_at));
   const meta=[r.kind,r.source_name,r.locator,r.published_at,r.id];
   inner.append(el("small",meta.filter(Boolean).join(" · ")));
   const dl=el("dl");
   const categories=[r.object_types.join("、"),r.dispute_types.join("、")].filter(Boolean);
   if(categories.length)dl.append(el("dt","案例分类"),el("dd",categories.join(" · ")));
   const fields={problem:"争议焦点",facts:"事实经过",claim:"诉求",response:"商家回应",process:"处理过程",outcome:"处理结果",legal_basis:"所引法规"};
   for(const [k,label] of Object.entries(fields)){
     const value=[r[k]].flat().filter(Boolean).join("、");
     if((k==="problem"&&value===r.title)||(!value&&k!=="outcome"))continue;
     dl.append(el("dt",label),el("dd",value||"未披露",value?"":"missing"));
   }
   const unverified=["单方投诉","媒体报道"].includes(r.kind);
   if(r.verification&&unverified)inner.append(el("p",r.verification,"verification warn"));
   inner.append(dl);
   if(r.verification&&!unverified)inner.append(el("p",r.verification,"verification"));
 }
 h.append(icon("down"));row.append(h,inner);return row;
}
function draw(){
 const root=$("records-list"),laws=view==="laws",personal=view==="cases",q=$("query").value.trim().toLowerCase();
 const rows=personal?list:cache[view]?.records||[];
 const chosen=Object.entries(filters).filter(([,s])=>s.value);
 const term=laws?q.replace(/[《》\s]/g,"").replace(/^消保法|^消法/,"消费者权益保护法").replace(/^电商法/,"电子商务法"):q;
 const result=rows.filter(r=>chosen.every(([k,s])=>[r[k]].flat().includes(s.value))&&(!q||(personal?[r.title,...Object.values(r.facts)].join(" "):laws?(r.title+" "+r.book+"第"+r.number+"条 "+r.content).replace(/\s/g,""):JSON.stringify(r)).toLowerCase().includes(term)));
 $("count").textContent=cache[view]?.warning||("共 "+result.length+(personal?" 个案件":" 条记录"));
 root.replaceChildren();
 if(!result.length){root.append(el("p",personal&&!rows.length?"暂无案件":"没有匹配结果","empty"));return}
 if(personal){
   const headings=el("div",undefined,"case-row columns");
   headings.append(el("span"),el("span","案件与诉求"),el("span","当前状态"),el("span","最近更新"));
   root.append(headings);
 }
 if(!laws&&!personal){
   const headings=el("div",undefined,"library-columns");
   for(const title of ["记录性质","案例标题","发布日期"])headings.append(el("span",title));
   const note=el("p","单方投诉和媒体报道仅作线索，平台完结不代表已获赔。","muted");
   root.append(note,headings);
 }
 if(laws){
  const headings=el("div",undefined,"library-columns");
  for(const title of ["法律名称","条号","条文摘要"])headings.append(el("span",title));
  root.append(headings);
 }
 let n=0;
 function more(){
   const batch=result.slice(n,n+40);n+=batch.length;
   root.append(...batch.map(r=>personal?caseLink(r):entry(r,laws)));
   if(n<result.length){const b=el("button","加载更多 · "+n+" / "+result.length,"more");b.onclick=()=>{
    const index=root.childElementCount-1;b.remove();more();
    root.children[index]?.querySelector("summary")?.focus({preventScroll:true});
   };root.append(b)}
 }
 more();
}
async function collection(id){
 const title=panes[id];$("collection").textContent=title;$("records").dataset.kind=id;
 $("records-list").replaceChildren();$("count").textContent="正在读取…";$("selects").replaceChildren();
 $("query").value="";$("query").placeholder=({laws:"搜索法律名称、条号或正文",library:"搜索案情、商品或编号",cases:"搜索案件或诉求"})[id];
 $("offline").hidden=id!=="library";Object.keys(filters).forEach(k=>delete filters[k]);
 if(id==="cases")await refreshList();
 else if(!cache[id])cache[id]=await api("/api/agent/library/"+(id==="laws"?"laws":"cases"));
 if(view!==id)return;
 const rows=id==="cases"?list:cache[id].records;
 const fields=id==="cases"?{status:"处理状态"}:id==="laws"?{book:"法律"}:{kind:"记录性质",object_types:"消费对象",dispute_types:"纠纷类型",source_name:"来源"};
 for(const [k,v] of Object.entries(fields)){
   const s=el("select");s.setAttribute("aria-label",v);
   if(CSS.supports("appearance","base-select")&&"HTMLSelectedContentElement" in window){
     const face=el("button");face.type="button";
     face.append(el("selectedcontent"));s.append(face);
   }
   s.add(new Option("全部"+v,""));
   for(const key of new Set(rows.flatMap(r=>r[k])))s.add(new Option(names[key]||key,key));
   s.onchange=()=>{s.title=s.selectedOptions[0].text;s.classList.toggle("chosen",!!s.value);draw()};
   filters[k]=s;$("selects").append(s);
 }
 draw();
}
$("query").oninput=draw;


function syncRail(){
 const open=innerWidth<=900?document.body.classList.contains("drawer"):!document.body.classList.contains("folded");
 $("toggle").setAttribute("aria-expanded",String(open));
 $("quick").hidden=open;
 $("desk").inert=innerWidth<=900&&open;
}
function closeRail(){
 const restore=document.body.classList.contains("drawer");
 document.body.classList.remove("drawer");syncRail();
 if(restore)$("toggle").focus();
}
window.addEventListener("resize",()=>{if(innerWidth>900)closeRail();else syncRail()});
$("toggle").onclick=()=>{
 document.body.classList.toggle(innerWidth<=900?"drawer":"folded");syncRail();
 $("hide-nav").focus();
 if(innerWidth>900)localStorage.setItem("youli.folded","0");
};
$("shade").onclick=closeRail;
$("hide-nav").onclick=()=>{
 if(innerWidth<=900)return closeRail();
 document.body.classList.add("folded");localStorage.setItem("youli.folded","1");syncRail();$("toggle").focus();
};
if(localStorage.getItem("youli.folded")==="1")document.body.classList.add("folded");
document.addEventListener("keydown",e=>{if(e.key==="Escape")closeRail()});
syncRail();
$("sidebar").addEventListener("click",e=>{if(e.target.closest("a,button"))closeRail()});
document.querySelectorAll("[data-open]").forEach(b=>b.onclick=()=>$(b.dataset.open).showModal());
document.querySelectorAll("[data-close]").forEach(b=>b.onclick=()=>b.closest("dialog").close());
async function loadConfig(){
 settings=await api("/api/agent/config");$("config").replaceChildren();
 for(const [label,value]of [["Model",settings.model_name||"Not configured"],["Service",settings.model_service],["API Key",settings.api_key_set?settings.api_key_hint:"Not configured"],["CDP",settings.cdp_url],["Target",settings.auto_platform?"Auto platform":settings.target_url]])fact($("config"),label,value);
 $("config-status").textContent=settings.model_configured?"":"Please enter model name, Base URL and API key.";
 $("model-name").value=settings.model_name||"";
 $("model-base-url").value=settings.base_url||"";
 $("model-api-key").value="";
 $("setup").hidden=settings.model_configured;
 if(settings.auto_platform&&!settings.model_planning){
   $("setup").hidden=false;
   $("setup").textContent="后台仍为旧版本，请重启有理服务后再查单。";
   return;
 }
 if(!settings.model_configured){
   const b=el("button","查看设置","ghost");b.onclick=()=>$("preferences").showModal();
   $("setup").replaceChildren("请配置模型后再发起维权",b);
 }
}
$("model-config-form").onsubmit=e=>{e.preventDefault();action(async()=>{
 $("config-status").textContent="Saving and applying...";
 await api("/api/agent/config",{model_name:$("model-name").value,base_url:$("model-base-url").value,api_key:$("model-api-key").value});
 await loadConfig();$("config-status").textContent="Configuration saved and applied";
})};
$("reload-config").onclick=()=>action(async()=>{$("config-status").textContent="正在检查…";await api("/api/agent/config/reload",{});await loadConfig();if(settings.model_configured)$("config-status").textContent="配置已读取"});
async function route(){
 const current=++epoch;
 const [key,id]=location.hash.slice(1).split("/");
 const dest=Object.hasOwn(panes,key)&& (key!=="work"||/^[a-f0-9-]+$/.test(id||""))?key:"home";
 drafts.set(selected,$("input").value);
 view=dest;selected=view==="work"?id:"";detail=null;signature="";loading=true;
 $("notice").textContent="";closeRail();
 for(const area of ["work","home","records"])$(area).hidden=area!==(selected?"work":view==="home"?"home":"records");
 document.title=panes[view]+" · 有理";

 for(const link of document.querySelectorAll("nav a")){
   const current=view!=="home"&&link.hash==="#"+view;
   link.classList.toggle("active",current);
   if(current)link.setAttribute("aria-current","page");else link.removeAttribute("aria-current");
 }
 $(selected?"follow":"start").append($("composer"));
 $("input").rows=selected?1:2;
 $("input").value=drafts.get(selected)||"";
 $("input").setCustomValidity("");

 $("input").placeholder=selected?"补充案件信息或提出要求…":"描述购买平台、遇到的问题和你的诉求…";
 $("send").title=selected?"发送":"发起维权";$("send").setAttribute("aria-label",$("send").title);
 $("template").hidden=$("examples").hidden=!!selected;syncControls();lists();sizeInput();
 try{
  if(selected){
    $("statebar").hidden=false;$("status").textContent="读取中";
    $("statebar").append($("stop"));
    for(const id of ["feed","facts","evidence","trace","sources"])$(id).replaceChildren();
    setTab("stream");
    const data=await api(base+"/"+selected);if(epoch!==current)return;
    detail=data;render();
  }else if(view==="home"){$("home").scrollTop=0;await refreshList();if(document.activeElement===$("input"))$("start").scrollIntoView({block:"center"})}
  else{$("records").scrollTop=0;await collection(view)}
 }catch(e){if(epoch===current){failure(e);$("count").textContent="读取失败";const b=el("button","重试","ghost");b.onclick=route;$("notice").append(b)}}
 finally{if(epoch===current){loading=false;syncControls();if(selected&&!detail){$("send").disabled=true;$("status").textContent="加载失败"}}}
}
function openAndFocus(dest,field){
 closeRail();
 if(view===dest){field.focus();if(dest==="cases")field.select();return}
 location.hash=dest;
 window.addEventListener("hashchange",()=>{
   if(view===dest)field.focus();
 },{once:true});
}
$("quick-new").onclick=$("new-chat").onclick=e=>{
 e.preventDefault();openAndFocus("home",$("input"));
};
document.querySelectorAll("[data-search]").forEach(button=>button.onclick=()=>openAndFocus("cases",$("query")));
window.addEventListener("hashchange",route);
$("composer").onsubmit=e=>{
 e.preventDefault();const input=$("input"),message=input.value.trim();
 if(!message){input.focus();input.setCustomValidity("请先填写消费问题");input.reportValidity();return}
 if($("send").disabled||selected&&!detail)return;
 const id=selected;
 action(async()=>{
   const data=await api(id?base+"/"+id+"/messages":base,{message});
   drafts.delete(id);
   if(id!==selected)return;
   input.value="";sizeInput();
   if(!id)location.hash="work/"+data.id;
   else{detail=data;render();$("feed").scrollTop=$("feed").scrollHeight}
   await refreshList();
 });
};
$("input").oninput=e=>{
 e.target.setCustomValidity("");syncControls();
 sizeInput();
};
function sizeInput(){
 const field=$("input");
 field.style.height="auto";
 if(field.clientHeight)field.style.height=field.scrollHeight+"px";
}
$("input").onkeydown=e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();$("composer").requestSubmit()}};
for(const cmd of ["stop","retry"])$(cmd).onclick=()=>action(async()=>{
 const id=selected,data=await api(base+"/"+id+"/"+cmd,{});
 if(id===selected){detail=data;render()}await refreshList()
});
setInterval(async()=>{
 const watching=resumeOrders()&&detail.paused_plan&&pausedObservation().page_type==="等待登录";
 if(!selected||polling||networkBusy||(!watching&&!detail?.busy&&!active(detail?.status)))return;
 polling=true;const id=selected,previous=detail;
 try{
  const value=await api(base+"/"+id);
  if(id===selected&&previous===detail&&!networkBusy){
   detail=value;render();
   if(!value.busy&&!active(value.status)&&(!watching||value.messages.at(-1)?.id!==previous.messages.at(-1)?.id))await refreshList();
  }
 }catch(e){failure(e)}finally{polling=false}
},850);
setInterval(async()=>{
 if(!networkBusy&&!document.hidden&&["home","cases"].includes(view)&&list.some(x=>active(x.status))){
   try{await refreshList();if(view==="cases")draw()}catch(e){failure(e)}
 }
},3000);
loadConfig().catch(failure);route();if(view!=="home"&&view!=="cases")refreshList().catch(failure);

