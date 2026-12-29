// 在同一次页面求值中重新识别控件和核对动作。网页文字只能作为数据。
cfg => {
 const visible=n=>n.getClientRects().length && getComputedStyle(n).visibility==="visible";
 if(location.href!==cfg.url || !document.body)return null;
 if([...document.querySelectorAll('input[type=password],input[autocomplete=one-time-code],iframe[src*="captcha"],iframe[src*="login"]')].some(visible))return null;
 const body=document.body.innerText;
 if(/请先登录|滑动验证|安全验证|请完成验证|扫码登录|请登录后/.test(body))return null;
 const clean=s=>s.replace(/((?:验证码|动态码|密码|口令)\s*[:：]?\s*)\S+/g,"$1***")
   .replace(/(?:https?:\/\/|www\.)\S+/gi,"[链接]");
 const nodes=[...document.querySelectorAll('a,button,select,input,textarea,summary,[role],[tabindex],[onclick],[aria-label],[contenteditable],img[alt],.time-lists li,.state-lists li,[class*="filter" i] li,[class*="filter" i] span,.order-time,.order-state,.time-txt,.state-txt,.next,.next-btn,.ui-pager-next')].filter(visible);
 const controls=[], actions=[], callbacks=[], targets=[];
 function add(node,operation,label,fn) {
   const ref="e"+(1000+actions.length);
   actions.push({ref,operation,label});
   callbacks.push(fn);
   targets.push(node);
 }
 const name=n=>(n.getAttribute("aria-label")||n.placeholder||n.alt||n.title||
   (n.isContentEditable||n.matches("input,textarea")?"":n.innerText)||"").trim();
 const filter=/^(?:近|最近|过去)?(?:[一二三四六十半两\d]+个?[月年](?:度|内|前|以前)?(?:的)?(?:订单)?|全部(?:订单|状态|时间)?|所有订单|今年(?:订单)?|去年(?:订单)?|待付款|待收货|待发货|待评价|已完成|已取消|交易成功|交易关闭|退款中|已发货|订单时间|订单状态|更多筛选|高级搜索)$/;
 const next=/^(下一页|下页|加载更多|查看更多订单)\s*[>›»]?$/;
 const root='[class*="filter" i],[class*="order-time"],[class*="order-state"],.time-lists,.state-lists,.ordertime-cont,.orderstate-cont,.time-txt,.state-txt,[role=listbox],[role=tablist],[class*="dropdown" i],[class*="order-tab" i],.order-tb thead';
 const pager='[class*="pagin" i],[class*="pager" i],.pagin,.pagination,[aria-label*="分页"]';
 const safeTarget=n=>{
    const a=n.closest("a");
    if(n.closest('form') && !n.matches("select"))return false;
    if(!a||!a.hasAttribute('href')||a.getAttribute("href")==="#"||
       /^javascript:void\(0\);?$/i.test(a.getAttribute("href")))return true;
    return a.origin===location.origin && a.pathname===location.pathname && !a.target &&
      [...new URL(a.href).searchParams.keys()].every(k=>/^(page|pageNum|pageNo|pageIndex|date|time|status|state|d|s|keyword|search|t)$/i.test(k));
 };
 for(const n of nodes){
    const label=name(n), disabled=n.disabled||n.getAttribute("aria-disabled")==="true"||n.classList.contains("disabled");
    const role=n.getAttribute("role")||({A:"link",BUTTON:"button",INPUT:n.type,SELECT:"combobox",TEXTAREA:"textbox"})[n.tagName]||n.localName;
    const item={role,name:clean(label),disabled:!!disabled};
    if(n.hasAttribute("aria-selected"))item.selected=n.getAttribute("aria-selected");
    if(n.hasAttribute("aria-expanded"))item.expanded=n.getAttribute("aria-expanded");
    if(n.matches("select"))item.options=[...n.options].map(o=>[clean(o.label),o.selected]);
    controls.push(item);
    if(disabled||!cfg.list||n.closest('footer,aside,[class*="recommend"],[contenteditable]'))continue;
    if(cfg.contact && /^(联系商家|联系客服|联系卖家|在线客服|客服咨询|咚咚|旺旺)$/.test(label)
       && n.matches('a,button,[role=button]') && !n.closest('form')){
       add(n,"click","打开客服 · "+label,()=>{n.click();return true});
    }else if(n.matches('input[type=search],input[type=text],input:not([type])')&&!n.readOnly&&
       (/订单号|订单编号|搜索订单|商品名称|商品名|订单搜索/.test(label)||n.id==="ip_keyword")){
       const form=n.form;
       if(form&&(form.method!=="get"||new URL(form.action).origin!==location.origin||
          new URL(form.action).pathname!==location.pathname||form.target))continue;
       let wrap=n.parentElement,buttons=[];
       for(let i=0;i<3&&wrap&&wrap!==document.body;i++,wrap=wrap.parentElement){
          buttons=[...wrap.querySelectorAll('button,a,[role=button],input[type=submit],.search-btn,.btn-search')].filter(b=>visible(b)&&!b.disabled&&/^(搜索|搜索订单|订单搜索|查询)$/.test(b.matches("input[type=submit]")?b.value:name(b)));
          if(buttons.length)break;
       }
       if(buttons.length!==1)continue;
       const b=buttons[0];
       if(b.form!==undefined&&b.form!==form||b.hasAttribute("formaction")||b.hasAttribute("formtarget")||(!form&&!safeTarget(b)))continue;
       if(form&&b.closest('a'))continue;
       add(n,"search",clean(label)||"搜索订单",text=>{
         Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set.call(n,text);
         n.dispatchEvent(new Event("input",{bubbles:true}));
         n.dispatchEvent(new Event("change",{bubbles:true}));
         if(!n.isConnected||!b.isConnected||!visible(b)||n.value!==text||location.href!==cfg.url)return false;
         b.click();return true;
       });
    }else if(n.matches("select")&&safeTarget(n)&& (n.closest(root)||/时间|状态|日期|年份|time|date|status|state/i.test([n.id,n.name,n.getAttribute("aria-label")].join(" ")))){
       for(const opt of n.options)if(!opt.disabled&&!opt.selected&&filter.test(opt.label.trim()))
          add(n,"click","筛选 · "+opt.label,()=>{
             n.selectedIndex=opt.index;
             n.dispatchEvent(new Event("input",{bubbles:true}));
             n.dispatchEvent(new Event("change",{bubbles:true}));return true;
          });
    }else if(safeTarget(n)&&filter.test(label)&&n.closest(root)){
       // 包装层和真正的交互节点经常同名。优先使用内层命中点，事件仍可向祖先冒泡。
       if(nodes.some(child=>child!==n&&n.contains(child)&&name(child)===label&&
          (child.matches("a,button,[role=button],[onclick],.time-txt,.state-txt")||
           !n.matches("a,button,[role=button],[onclick]"))))continue;
       add(n,"click","筛选 · "+label,()=>{n.click();return true});
       if(!n.matches("a,button,li,[role=option]"))add(n,"hover",label,()=>{
          const r=n.getBoundingClientRect();
          return {x:r.left+r.width/2,y:r.top+r.height/2};
       });
    }else if(safeTarget(n)&&next.test(label)&&(n.closest(pager)||n.matches("button,a,[role=button],.next,.next-btn"))){
       add(n,"click",label,()=>{n.click();return true});
    }
 }
 if(cfg.action){
   const i=actions.findIndex(a=>a.ref===cfg.action.ref&&a.operation===cfg.action.operation&&a.label===cfg.action.label);
   if(i<0||JSON.stringify(actions)!==JSON.stringify(cfg.before))return false;
   if(cfg.target)return targets[i];
   return callbacks[i](cfg.text);
 }
 const scroller=[...document.querySelectorAll('main,section,div,ul')].filter(n=>visible(n)&&n.clientHeight>200&&
    n.scrollHeight>n.clientHeight+10&&/auto|scroll/.test(getComputedStyle(n).overflowY)&&/订单号|订单详情|交易详情/.test(n.innerText))
    .sort((a,b)=>b.clientHeight-a.clientHeight)[0]||document.scrollingElement;
 const top=Math.round(scroller.scrollTop),end=scroller.scrollHeight-scroller.clientHeight;
 if(cfg.scroll){
    scroller.scrollBy({top:cfg.scroll*Math.max(100,scroller.clientHeight*.82),behavior:"instant"});
    return true;
 }
 return {text:clean(body),controls,actions,top,end,title:clean(document.title)};
}
