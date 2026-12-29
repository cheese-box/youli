"""仅针对可同时核对订单、官方客服链接和当前会话标识的网页聊天。"""

from urllib.parse import parse_qs, urlsplit

from app.agent.browser import BrowserEffectUnknown, BrowserRejected
from app.storage import fingerprint

# 仅接受绑定到唯一收件人的可见会话区域。没有结构化身份标识时不能用标题猜测。
CHAT = r"""cfg => {
 const visible = node => node.getClientRects().length &&
   getComputedStyle(node).visibility==="visible";
 const one = (root,selector) => {
   const list=[...root.querySelectorAll(selector)].filter(visible);
   return list.length===1?list[0]:null;
 };
 const inspect=()=>{
   if(location.href!==cfg.url ||
      document.querySelector('input[type=password],iframe[src*="captcha"]'))return;
   const panel=cfg.flexible?document:one(document,cfg.panel);
   if(!panel||(!cfg.flexible&&panel.getAttribute(cfg.attr)!==cfg.peer))return;
   const title=one(panel,'.chat-title,.shop-name,.seller-name,[data-chat-title],'+
     '.chat-header h1,.chat-header h2,[class*=chatHeader] h2');
   const input=one(panel,'textarea,[contenteditable=true][role=textbox],div[contenteditable=true]');
   let send=one(panel,'button.send-btn,button.send-button,button[data-action=send]');
   if(!send&&cfg.flexible){
     const buttons=[...panel.querySelectorAll('button,[role=button],a.btn-send,.btn-send')]
        .filter(n=>visible(n)&&n.innerText.trim()==="发送");
     if(buttons.length===1)send=buttons[0];
   }
   if(!title||!input||!send||input.disabled||input.readOnly||send.form||send.innerText.trim()!=="发送")return;
   const name=title.innerText.trim();
   if(!name||name.length>80)return;
   const incoming=[...panel.querySelectorAll(
     '[data-role="incoming"],.message-item.receive,.message-item.incoming'
   )].filter(visible);
   const reply=(incoming.at(-1)?.innerText||"").trim().slice(-800);
   return {input,send,info:{name,reply}};
 };
 const state=inspect();
 if(!state)return null;
 if(!cfg.text)return state.info;
 const {input,send}=state;
 const read=()=>input.isContentEditable?input.textContent:input.value;
 if(read()||JSON.stringify(state.info)!==JSON.stringify(cfg.expected))return null;
 if(input.isContentEditable)input.textContent=cfg.text;
 else Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,"value")
     .set.call(input,cfg.text);
 input.dispatchEvent(new Event("input",{bubbles:true}));
 const after=inspect();
 if(!after||after.input!==input||after.send!==send||send.disabled||send.getAttribute("aria-disabled")==="true"
    ||read()!==cfg.text||JSON.stringify(after.info)!==JSON.stringify(state.info))return null;
 send.click();
 return true;
}"""


def binding(session):
    url = urlsplit(session.url)
    if url.scheme != "https" or url.netloc not in {
        "chat.jd.com",
        "jdcs.jd.com",
        "webww.taobao.com",
    }:
        return None
    params = parse_qs(url.query)
    attrs = {
        "venderId": "data-vender-id",
        "vendorId": "data-vendor-id",
        "shopId": "data-shop-id",
        "uid": "data-uid",
        "nick": "data-nick",
    }
    keys = params.keys() & attrs.keys()
    if session.autonomous_contact:
        return dict(url=session.url, flexible=True)
    if len(keys) != 1:
        return None
    key = keys.pop()
    attr = attrs[key]
    return dict(
        url=session.url,
        peer=params[key][0],
        attr=attr,
        panel=f".chat-window[{attr}],.chat-panel[{attr}],[data-chat-session][{attr}]",
    )


def chat_view(page, session):
    cfg = binding(session)
    if not cfg or page.url != session.url:
        return None
    info = page.evaluate(CHAT, cfg)
    if not info:
        return None
    return dict(
        page_type="客服会话",
        order=session.order,
        recipient=info["name"],
        recipient_id=fingerprint([session.target, session.url, session.order, info["name"]]),
        chat_url="https://" + urlsplit(session.url).netloc,
        reply=info["reply"],
        summary="已核对客服会话和订单，等待根据最新页面决定下一步。",
    )


def send_chat(page, session, text, effect):
    view = session.chat
    session.chat = {}
    cfg = binding(session)
    if not cfg or page.url != session.url:
        raise BrowserRejected("客服页面已切换，未发送。")
    with effect() as approved:
        if approved["recipient_id"] != view["recipient_id"] or approved[
            "reply_hash"
        ] != fingerprint(view["reply"]):
            raise BrowserRejected("接待方或回复变化，未发送。")
        expected = dict(name=view["recipient"], reply=view["reply"])
        try:
            clicked = page.evaluate(CHAT, dict(**cfg, text=text, expected=expected))
        except Exception:
            raise BrowserEffectUnknown(
                "无法确认是否已发送，请核实客服窗口，不能自动重试。"
            ) from None
        if not clicked:
            raise BrowserRejected("客服、草稿或控件已变化，未点击发送，请检查窗口。")
    return dict(ok=True, summary="已点击发送，仍需核实送达情况和商家回复。")
