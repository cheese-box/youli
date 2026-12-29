"""只在批准的确切地址操作。选择器来自本地配置，模型只能使用观察编号。"""

INSPECT = r"""
(raw) => {
 const cfg=JSON.parse(raw);
 const allowed=()=>cfg.urls.some(url=>location.href===new URL(url).href);
 if(!allowed())return {ok:false};
 const text=(document.body?.innerText||"").slice(-12000);
 const visible=n=>!!n.getClientRects().length && getComputedStyle(n).visibility==="visible";
 const human=!!document.querySelector('input[type=password],[data-youli-human-required="true"]');
 const nodes=[],elements=[];
 for(const n of document.querySelectorAll('button,a,input,[role=button]')){
    if(!visible(n)||n.disabled||n.closest('[inert],[aria-disabled=true]'))continue;
    if(n.matches(cfg.send)||n.matches(cfg.input))continue;
    const label=(n.innerText||n.getAttribute('aria-label')||n.placeholder||'').trim();
    if(!label||label.length>80||/发送|提交|申请|付款|购买|支付|撤销|接受|同意|登录|删除|确认|取消|授权|投诉|验证码|退款|转账|下单/.test(label))continue;
    let operation='';
    if(cfg.nav && n.matches(cfg.nav) && n.tagName==='BUTTON' && !n.form &&
        /^(查看|联系商家|联系客服|我的订单|订单详情|商品详情|售后进度|下一页|上一页|返回订单|搜索)/.test(label))
        operation='click';
    if(cfg.search && n.matches(cfg.search) && n.matches('input[type=search]') && !n.readOnly)
        operation='fill';
    if(!operation)continue;
    elements.push({ref:'e'+nodes.length,label,operation});
    nodes.push(n);
    if(nodes.length===40)break;
 }
 const result={ok:true,url:location.href,title:document.title.slice(0,120),text,elements,
  chat_input_available:!!document.querySelector(cfg.input),
  send_button_available:!!document.querySelector(cfg.send),
  requires_human:human,scroll:[scrollX,scrollY]};
 if(!cfg.action)return result;
 if(human)return {ok:false};
 if(JSON.stringify(result)!==JSON.stringify(cfg.before))return {ok:false,stale:true};
 const {operation,ref,text:value}=cfg.action;
 if(operation==='click'||operation==='fill'){
    const i=elements.findIndex(e=>e.ref===ref && e.operation===operation);
    if(i<0)return {ok:false};
    const node=nodes[i];
    if(operation==='click')node.click();
    else {
       node.value=value;
       node.dispatchEvent(new Event('input',{bubbles:true}));
       if(node.value!==value)return {ok:false};
    }
 }else if(operation==='scroll_down'||operation==='scroll_up'){
    window.scrollBy({top:innerHeight*(operation==='scroll_down'?0.8:-0.8),behavior:'instant'});
 }
 return {ok:allowed(),changed:true};
}
"""


def classify(view):
    text = view["text"]
    if view["requires_human"]:
        return "人工接管"
    if view["chat_input_available"] and view["send_button_available"]:
        return "客服会话"
    if "订单详情" in text and "订单列表" not in text:
        return "订单详情"
    if "我的订单" in text or "订单列表" in text:
        return "订单列表"
    if "订单" in text and ("¥" in text or "订单详情" in text):
        return "订单详情"
    if "售后进度" in text:
        return "售后进度"
    if "商品详情" in text:
        return "商品详情"
    return "其他"
