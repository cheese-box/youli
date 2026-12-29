"""真实平台的受限浏览器工具。页面链接留在本机，模型只能选择本次观察中的引用。"""

import re
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from app.agent.browser import BrowserEffectUnknown, BrowserRejected, BrowserUnavailable, StaleView
from app.agent.evidence import archive
from app.agent.market_chat import chat_view, send_chat
from app.agent.order_surface import Surface
from app.agent.repository import RunStopped
from app.agent.visible_browser import interactive_endpoint, open_platform_tab, reveal, version
from app.storage import DomainError


@dataclass
class Session:
    target: str
    url: str
    kind: str = "订单列表"
    snapshot: str = ""
    links: dict = field(default_factory=dict)
    order: dict = field(default_factory=dict)
    run: str = ""
    open_contact: bool = False
    communicate: bool = False
    autonomous_contact: bool = False
    chat: dict = field(default_factory=dict)
    selection: str = ""
    grant_id: str = ""
    waiting_login: bool = False
    surface: Surface = field(default_factory=Surface)
    pending_reply: dict = field(default_factory=dict)


def login_destination(platform, url, original):
    """首页仅用于识别登录回跳，不读取主页或在主页执行操作。"""
    if url == original or platform.matches(url):
        return True
    u = urlsplit(url)
    allowed = (
        {"www.jd.com", "home.jd.com"}
        if "passport.jd.com" in platform.login_hosts
        else {"www.taobao.com", "www.tmall.com", "i.taobao.com"}
    )
    return u.scheme == "https" and u.netloc in allowed and u.path in {"", "/", "/index.html"}


def observe_after_send(page, session, check, view):
    previous = session.pending_reply
    if not previous:
        return view
    session.pending_reply = {}
    # 等待客服异步回复时不消耗新的模型轮次，期间仍然检查撤销和到期。
    for _ in range(10):
        if view.get("recipient_id") != previous["recipient_id"]:
            return handoff("需要核实", "客服会话已变化，请核实发送结果。")
        if view.get("reply") and view["reply"] != previous["reply"]:
            return view
        page.wait_for_timeout(1000)
        check()
        view = chat_view(page, session) or {}
    if view.get("recipient_id") != previous["recipient_id"]:
        return handoff("需要核实", "客服会话已变化，请核实发送结果。")
    if view.get("reply") and view["reply"] != previous["reply"]:
        return view
    session.pending_reply = previous
    return dict(**view, waiting_reply=True, requires_human=True)


# 仅使用在当前页面发现的、目标明确的只读地址。移除跟踪参数及任何回跳地址。
def safe_link(platform, raw, kind):
    try:
        u = urlsplit(raw)
        if u.scheme != "https" or u.netloc != u.hostname or "\\" in raw or len(raw) > 2500:
            return None
        params = parse_qs(u.query, max_num_fields=36)
    except ValueError:
        return None
    jd = platform.orders.startswith("https://order.jd.com/")
    if kind == "下一页" and platform.matches(raw):
        keys = {"page", "pageNum", "pageNo", "pageIndex", "d", "s"}
        if not any(k.startswith("page") and k in params for k in keys):
            return None
    elif kind == "订单详情":
        paths = (
            {
                ("details.jd.com", "/normal/item.action"),
                ("order.jd.com", "/normal/item.action"),
                ("order.jd.com", "/center/orderDetails.action"),
                ("details.jd.com", "/normal/itemDetail.action"),
            }
            if jd
            else {
                ("item.trade.taobao.com", "/trade/detail/trade_item_detail.htm"),
                ("trade.taobao.com", "/trade/detail/trade_item_detail.htm"),
                ("trade.tmall.com", "/detail/orderDetail.htm"),
            }
        )
        if (u.hostname, u.path) not in paths:
            return None
        keys = {"orderid", "orderId", "biz_order_id", "bizOrderId", "parentOrderId"}
        if len(keys & params.keys()) != 1 or not any(
            re.fullmatch(r"\d{5,32}", params[k][0]) for k in keys & params.keys()
        ):
            return None
    elif kind == "客服入口":
        paths = (
            {
                ("chat.jd.com", "/index.action"),
                ("chat.jd.com", "/"),
                ("jdcs.jd.com", "/index.action"),
            }
            if jd
            else {
                ("www.taobao.com", "/wangwang/"),
                ("amos.alicdn.com", "/getcid.aw"),
                ("www.taobao.com", "/wangwang/index.htm"),
                ("webww.taobao.com", "/"),
            }
        )
        if (u.hostname, u.path) not in paths:
            return None
        keys = {
            "venderId",
            "vendorId",
            "shopId",
            "sku",
            "skuId",
            "entry",
            "pid",
            "pin",
            "site",
            "uid",
            "nick",
            "itemId",
        }
    else:
        return None
    keep = {}
    for key in sorted(keys & params.keys()):
        value = params[key][0]
        if len(params[key]) != 1 or not re.fullmatch(r"[\w.-]{1,80}", value):
            return None
        if kind != "客服入口" and not value.isdigit():
            return None
        keep[key] = value
    if kind == "客服入口" and not keep and u.query:
        return None
    return u._replace(query=urlencode(keep), fragment="").geturl()


# 不从页面读取输入值、Cookie 或聊天记录。不向站点注入用户描述。
READ = r"""cfg => {
 const here = new URL(cfg.url);
 if (location.href!==here.href) return {changed:true};
 const visible = x => x.getClientRects().length && getComputedStyle(x).visibility!=='hidden';
 const human='input[type=password],iframe[src*="captcha"],iframe[src*="login"]';
 const body=document.body?.innerText||'';
 if([...document.querySelectorAll(human)].some(visible) ||
    /请先登录|滑动验证|安全验证|请完成验证|扫码登录|请登录后/.test(body))
    return {human:true};
 const describe = node => {
    const text=node.innerText||'';
    const links=[],titles=[];
    let contact=false;
    for(const a of node.querySelectorAll('a,button,[data-nick],[role=button]')){
       if(!visible(a)||a.closest('aside,footer,[class*="recommend"],[class*="guess"]'))continue;
       const label=(a.innerText||a.title||a.getAttribute('aria-label')||
         a.querySelector('img')?.alt||'').trim().slice(0,120);
       if(cfg.products.includes(a.hostname)&&label)titles.push(label);
       const help=/联系卖家|联系商家|联系客服|在线客服|客服咨询|咚咚|旺旺/.test(label)||
           a.matches('.J_WangWang,[data-nick]');
       if(help)contact=true;
       if(a.href&&a.href.startsWith("https://")&&(help||/订单详情|交易详情|查看订单/.test(label)))
           links.push([help?'客服入口':'订单详情',a.href]);
    }
    return {titles:[...new Set(titles)].slice(0,12),links:links.slice(0,8),contact,
      number:text.match(/(?:订单编号|订单号|订单号码|交易编号|订单)\s*[:：]?\s*(\d{6,32})/)?.[1],
      date:text.match(/\d{4}[-/年]\d{1,2}[-/月]\d{1,2}/)?.[0],
      amount:text.match(/(?:实付|实付款|应付总额|实际付款|实付金额)[^0-9]{0,10}(\d+(?:\.\d{1,2})?)/)?.[1],
      status:text.match(/交易成功|已完成|待收货|待付款|已取消|退款成功|退款中|交易关闭|已签收|已发货/)?.[0]};
 };
 if(cfg.detail)return {detail:describe(document.body)};
 const rows=[],seen=new Set();
 for(const a of document.links){
   if(!cfg.products.includes(a.hostname)||!visible(a))continue;
   let row=a.parentElement;
   while(row&&row!==document.body){
      if(row.matches('tbody,[data-order-id],[class*="order-item"],[class*="orderItem"],[class*="trade-order"],[class*="orderCard"],[class*="order-card"]')&&
      /订单号|订单编号|订单详情|查看订单|交易成功|申请售后|确认收货|交易详情/.test(row.innerText))break;
      row=row.parentElement;
   }
   if(!row||row===document.body||seen.has(row))continue;
   seen.add(row);
   if((row.innerText.match(/订单号|订单编号/g)||[]).length>1)continue;
   rows.push(describe(row));
   if(rows.length>=60)break;
 }
 const next=[...document.links].find(a=>visible(a)&&
    /^(下一页|下页|下一页>)$/.test(a.innerText.trim()));
 const support=[...document.links].find(a=>visible(a)&&
    /^(平台客服|京东客服|淘宝客服|客服中心|在线客服)$/.test(a.innerText.trim())&&
    !a.closest('tbody,[data-order-id],[class*="order-item"]'));
 return {rows,next:next?.href,support:support?.href,
    more:scrollY+innerHeight<document.documentElement.scrollHeight-8};
}"""


def candidates(rows, texts, hint, selection=""):
    query = (hint or " ".join(texts[:5])).lower()
    query = re.sub(
        "京东|淘宝|天猫|购买|订单|退货|退款|客服|商品|一个|一台|商家|售后|打开|登录|继续|核对",
        " ",
        query,
    )
    words = set(re.findall(r"[a-z0-9]{3,}", query))
    words.update(re.findall(r"(?=([\u4e00-\u9fff]{2}))", query))
    matches = []
    for row in rows:
        number = row.get("number") or ""
        by_number = number and (
            number == hint
            if hint
            else any(re.search(r"(?<!\d)" + re.escape(number) + r"(?!\d)", t) for t in texts)
        )
        for title in row["titles"]:
            if re.search(r"\d{10,}|https?://|订单号|收货地址", title):
                continue
            match = (
                hint.lower() in title.lower() if hint else any(w in title.lower() for w in words)
            )
            if by_number or match:
                order = {"product": title[:100]}
                if number:
                    order["suffix"] = number[-4:]
                if row.get("date"):
                    order["purchase_date"] = row["date"]
                matches.append((order, row))
                break
    # 用户的补充只能在原有匹配结果内筛选，不能把相似商品切换到另一笔订单。
    if selection:
        numbers = re.findall(r"(?<!\d)\d{6,32}(?!\d)", selection)
        suffix = re.search(
            r"(?:尾号|后四位|末四位|^)\s*(?:是|为|[:：])?\s*(\d{4})(?!\d)", selection
        )
        date = re.search(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}", selection)
        if numbers:
            matches = [m for m in matches if m[1].get("number") in numbers]
        if date:
            matches = [
                m
                for m in matches
                if list(map(int, re.findall(r"\d+", date[0])))
                == list(map(int, re.findall(r"\d+", m[0].get("purchase_date", ""))))
            ]
        elif suffix:
            matches = [m for m in matches if m[0].get("suffix") == suffix[1]]
    return matches


def tab_id(context, page):
    session = context.new_cdp_session(page)
    try:
        return session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
    finally:
        session.detach()


def handoff(kind, reason):
    return dict(page_type=kind, summary=reason, requires_human=True, resume_orders=True)


def read_page(page, platform, session, texts, hint):
    """同时生成给模型的观察和仅供执行器使用的动作映射。"""
    url = page.url
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.netloc in platform.login_hosts:
        return handoff("等待登录", f"{platform.name}专用窗口需要登录，请登录后继续核对订单。"), {}
    if url != session.url and not (session.kind == "订单列表" and platform.matches(url)):
        return handoff("需要核实", "页面已离开授权地址，已停止读取，请核实当前窗口。"), {}
    if session.kind == "客服入口":
        if session.communicate and (session.order.get("suffix") or session.autonomous_contact):
            view = chat_view(page, session)
            if view:
                return view, {}
            return handoff(
                "需要核实", "无法同时核实接待方和发送控件，请人工核实客服窗口。未发送消息。"
            ), {}
        return dict(
            page_type="客服入口", summary="已导航至客服入口，未发送消息，请核实接待对象。"
        ), {}
    detail = session.kind == "订单详情"
    data = page.evaluate(READ, dict(url=url, products=platform.product_hosts, detail=detail))
    if data.get("changed") or page.url != url:
        raise StaleView("页面发生跳转，请重新观察。")
    if data.get("human"):
        return handoff("等待验证", "专用浏览器需要用户完成登录或安全验证。"), {}
    choices = []
    view = dict(page_type=session.kind)
    row = None
    if detail:
        row = data["detail"]
        number = row.get("number") or ""
        expected = session.order.get("suffix")
        ids = parse_qs(parsed.query)
        if (
            not number
            or not expected
            or not number.endswith(expected)
            or not any(number in values for values in ids.values())
        ):
            return handoff("需要核实", "无法确认详情对应的订单，未取证，请人工核实。"), {}
        view["order"] = {**session.order, "suffix": number[-4:]}
        for k, v in (("amount", "amount"), ("purchase_date", "date"), ("status", "status")):
            if row.get(v):
                view["order"][k] = row[v]
        view["summary"] = "已核对订单详情中的可见字段。"
        choices.append(("返回订单列表", platform.orders))
    else:
        found = candidates(data["rows"], texts, hint, session.selection)
        if not found and session.surface.query and session.surface.query != hint:
            found = candidates(data["rows"], texts, session.surface.query, session.selection)
        view["candidates"] = [order for order, _ in found]
        view["summary"] = f"当前页识别到 {len(found)} 笔可能相关的订单。"
        if len(found) > 1:
            view.update(
                summary="多个候选订单，请先按时间、商品或状态缩小范围，仍无法判断时询问用户。"
            )
        if len(found) == 1:
            view["order"], row = found[0]
        if not found and data.get("support"):
            view["contact_visible"] = True
            view["summary"] += " 页面有平台客服入口，尚未核实订单或商家。"
            link = safe_link(platform, data["support"], "客服入口")
            if session.open_contact and link:
                choices.append(("客服入口", link))
        if data.get("more"):
            view["can_scroll"] = True
        if data.get("next"):
            url = safe_link(platform, data["next"], "下一页")
            if url and url != page.url:
                choices.append(("下一页", url))
    if row:
        view["contact_visible"] = row["contact"]
        for kind, link in row["links"]:
            if kind == "客服入口" and not session.open_contact:
                continue
            if detail and kind != "客服入口":
                continue
            url = safe_link(platform, link, kind)
            if url and kind == "订单详情":
                number = row.get("number")
                if not number or not any(
                    number in v for v in parse_qs(urlsplit(url).query).values()
                ):
                    continue
            if url and (kind, url) not in choices:
                choices.append((kind, url))
        if row["contact"] and not session.open_contact:
            view["summary"] += " 已找到客服入口，未授权打开。"
        elif row["contact"] and not any(k == "客服入口" for k, _ in choices):
            view["summary"] += " 找到客服控件，但无可核实的只读链接，须人工打开。"
    links = {f"e{i}": pair for i, pair in enumerate(choices, start=1)}
    view["elements"] = [dict(ref=ref, label=kind) for ref, (kind, _) in links.items()]
    return view, links


def open_order_page(page, platform):
    from playwright.sync_api import TimeoutError as NavigationTimeout

    try:
        page.goto(platform.orders, wait_until="commit", timeout=20000)
    except NavigationTimeout:
        # 页面已提交或已跳到登录页时，其他资源仍可能处于加载中。
        if (
            not platform.matches(page.url)
            and urlsplit(page.url).hostname not in platform.login_hosts
        ):
            raise BrowserUnavailable(
                f"{platform.name}订单入口在 20 秒内未返回页面。请核对专用窗口中的网址及网络连接。"
            ) from None


class MarketBrowser:
    def __init__(self, settings, directory):
        self.settings = settings
        self.directory = directory
        self.tabs = {}
        self.logins = {}

    @staticmethod
    def login_complete(watch):
        endpoint, target, platform, original = watch
        try:
            response = httpx.get(endpoint.rstrip("/") + "/json/list", trust_env=False, timeout=1)
            response.raise_for_status()
            return any(
                isinstance(tab, dict)
                and tab.get("type") == "page"
                and tab.get("id") == target
                and login_destination(platform, tab.get("url", ""), original)
                for tab in response.json()
            )
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            return False

    def login_receipt(self, endpoint, session, platform, run_id, timeout=0):
        if not session or not endpoint.startswith(("http://", "https://")):
            return None
        deadline = time.monotonic() + timeout
        with httpx.Client(trust_env=False, timeout=1) as client:
            while True:
                try:
                    response = client.get(endpoint.rstrip("/") + "/json/list")
                    response.raise_for_status()
                    url = next(
                        (
                            tab.get("url", "")
                            for tab in response.json()
                            if tab.get("id") == session.target and tab.get("type") == "page"
                        ),
                        "",
                    )
                    parsed = urlsplit(url)
                    if parsed.scheme == "https" and parsed.netloc in platform.login_hosts:
                        session.waiting_login = True
                        session.chat = {}
                        session.links = {}
                        session.snapshot = ""
                        session.surface.current = {}
                        self.logins[run_id] = (endpoint, session.target, platform, session.url)
                        return dict(
                            ok=True,
                            platform=platform.name,
                            url=platform.orders,
                            **handoff("等待登录", "请在已打开的平台窗口完成登录。"),
                        )
                except (httpx.HTTPError, ValueError):
                    pass
                if time.monotonic() >= deadline:
                    return None
                time.sleep(0.25)

    def execute(
        self, platform, cid, run_id, action, args, texts, check, navigate, capture, effect=None
    ):
        try:
            from playwright.sync_api import TimeoutError as BrowserTimeout
            from playwright.sync_api import sync_playwright

            plan = check()
            self.logins.pop(run_id, None)
            stage = "启动专用浏览器"
            endpoint = interactive_endpoint(self.settings, self.directory)
            key = (cid, platform.orders)
            session = self.tabs.get(key)
            first = not session or session.run != run_id or session.grant_id != plan["_grant_id"]
            if (
                action == "observe_browser"
                and first
                and endpoint.startswith(("http://", "https://"))
            ):
                stage = "打开平台订单入口"
                check()
                target_id = open_platform_tab(endpoint, platform.orders)
                session = Session(
                    target_id, platform.orders, run=run_id, grant_id=plan["_grant_id"]
                )
                self.tabs[key] = session
            if action == "observe_browser":
                login = self.login_receipt(endpoint, session, platform, run_id, 3 if first else 0)
                if login:
                    check()
                    return login
            info = version(endpoint) if endpoint.startswith(("http://", "https://")) else None
            websocket = info.get("webSocketDebuggerUrl") if info else None
            with sync_playwright() as pw:
                stage = "接管已打开的平台标签"
                browser = pw.chromium.connect_over_cdp(websocket or endpoint, timeout=30000)
                stage = "定位订单标签页"
                context = browser.contexts[0]
                page = next(
                    (p for p in context.pages if session and tab_id(context, p) == session.target),
                    None,
                )
                current = bool(
                    page and session.run == run_id and session.grant_id == plan["_grant_id"]
                )
                if action in {"browser_action", "send_message"} and not current:
                    raise StaleView("原标签页或授权已变化，请重新观察。")
                if not current:
                    if not page or not platform.matches(page.url):
                        check()
                        page = context.new_page()
                        reveal(context, page)
                        check()
                        open_order_page(page, platform)
                    session = Session(
                        tab_id(context, page),
                        platform.orders,
                        run=run_id,
                        grant_id=plan["_grant_id"],
                    )
                    self.tabs[key] = session
                elif (
                    session.waiting_login
                    and page.url != session.url
                    and login_destination(platform, page.url, session.url)
                ):
                    if not platform.matches(page.url):
                        check()
                        open_order_page(page, platform)
                    session = Session(
                        session.target, platform.orders, run=run_id, grant_id=plan["_grant_id"]
                    )
                    self.tabs[key] = session
                if page.url in {"about:blank", "chrome://newtab/"}:
                    stage = "加载平台订单入口"
                    open_order_page(page, platform)
                reveal(context, page)
                check()
                stage = "读取或操作当前页面"
                session.autonomous_contact = bool(plan.get("autonomous_contact"))
                session.open_contact = plan.get("open_contact", False)
                session.communicate = plan.get("access") == "market_contact"
                session.surface.contact = session.autonomous_contact and session.open_contact
                session.selection = plan.get("selection", "")
                if action == "send_message":
                    if not session.communicate or session.kind != "客服入口" or not session.chat:
                        raise BrowserRejected("当前客服会话未经核实。")
                    previous = session.chat
                    sent = send_chat(page, session, args["text"], effect)
                    session.pending_reply = previous
                    return sent
                hint = plan.get("order_hint", "")
                if action == "browser_action":
                    return self._move(page, session, platform, texts, hint, args, navigate)
                if platform.matches(page.url):
                    from playwright.sync_api import TimeoutError as PlaywrightTimeout

                    try:
                        page.wait_for_function(
                            """hosts=>[...document.links].some(a=>hosts.includes(a.hostname))
                               || document.querySelector('input[type=password]')""",
                            arg=platform.product_hosts,
                            timeout=4000,
                        )
                    except PlaywrightTimeout:
                        pass
                stage = "读取订单列表、详情或客服页面"
                view, links = read_page(page, platform, session, texts, hint)
                session.surface.current = {}
                if (
                    plan.get("page_access")
                    and view["page_type"] in {"订单列表", "订单详情"}
                    and not view.get("requires_human")
                ):
                    before = page.url
                    if not platform.matches(before) and before != session.url:
                        raise StaleView("页面已跳转，未读取。")
                    stage = "读取页面控件、无障碍树或视觉截图"
                    session.surface.observe(
                        page,
                        view,
                        session.kind == "订单列表",
                        hint,
                        url=before,
                        vision=plan.get("vision", False),
                    )
                    if page.url != before:
                        session.surface.current = {}
                        raise StaleView("页面已变化。")
                session.waiting_login = view["page_type"] == "等待登录"
                if session.pending_reply and not view.get("requires_human"):
                    view = observe_after_send(page, session, check, view)
                    if view.get("waiting_reply"):
                        view["summary"] = "暂未看到新的客服回复，未重复发送。"
                if session.waiting_login and endpoint.startswith(("http://", "https://")):
                    self.logins[run_id] = (endpoint, session.target, platform, session.url)
                session.chat = view if view.get("recipient_id") else {}
                session.snapshot = secrets.token_hex(8)
                session.links = links
                if session.surface.current:
                    session.surface.current.update(
                        snapshot=session.snapshot,
                        elements=view.get("elements", []),
                        page_type=view["page_type"],
                    )
                if session.kind == "订单列表" and platform.matches(page.url):
                    session.url = page.url
                if not view.get("requires_human"):
                    session.order = view.get("order", {})
                result = dict(
                    ok=True,
                    platform=platform.name,
                    url=platform.orders,
                    snapshot=session.snapshot,
                    **view,
                )
                if view["page_type"] == "订单详情":
                    stage = "保存订单详情截图"
                    with capture() as enabled:
                        if enabled:
                            image = page.screenshot(type="png", timeout=5000)
                            after, _ = read_page(page, platform, session, texts, hint)
                            if (
                                any(
                                    after.get(k) != view.get(k)
                                    for k in ("page_type", "order", "requires_human")
                                )
                                or page.url != session.url
                            ):
                                raise StaleView("截图时订单变化，已放弃保存。")
                            result["evidence"] = archive(
                                self.directory, cid, {**result, "url": session.url}, image
                            )
                check()
                return result
        except ImportError:
            raise BrowserUnavailable(
                "请运行 uv sync --locked --extra browser 安装浏览器依赖。"
            ) from None
        except (DomainError, RunStopped, BrowserUnavailable, BrowserRejected, BrowserEffectUnknown):
            raise
        except BrowserTimeout:
            if action == "observe_browser" and stage == "接管已打开的平台标签":
                login = self.login_receipt(endpoint, session, platform, run_id)
                if login:
                    check()
                    return login
            raise BrowserUnavailable(
                f"{platform.name}在「{stage}」时超时。请核实当前窗口后继续。"
            ) from None
        except Exception as error:
            raise BrowserUnavailable(
                f"无法启动可见窗口或读取{platform.name}页面（{type(error).__name__}）。"
                "请检查专用浏览器及网络后重试。"
            ) from None

    @staticmethod
    def _move(page, session, platform, texts, hint, args, navigate):
        if session.snapshot != args["snapshot"] or session.url != page.url:
            raise StaleView("页面已变化，请重新观察。")
        session.snapshot = ""
        view, links = read_page(page, platform, session, texts, hint)
        if (
            view.get("requires_human")
            or links != session.links
            or view.get("order", {}) != session.order
        ):
            raise StaleView("订单或控件已变化，未操作。")
        op = args["operation"]
        with navigate():
            if op == "click" and args["ref"] in links:
                label, dest = links[args["ref"]]
                try:
                    page.goto(dest, wait_until="commit", timeout=15000)
                except Exception:
                    if page.url != dest:
                        raise
                session.kind = "订单列表" if label in {"下一页", "返回订单列表"} else label
                session.url = dest
                session.surface.part = 0
            elif session.surface.current and (
                session.kind == "订单列表" or op in {"read_next", "read_previous", "wait"}
            ):
                # 客服可能接管当前标签，也可能新开窗口。只接续来自原标签的官方客服页。
                action = next((a for a in session.surface.actions if a["ref"] == args["ref"]), {})
                contact = op == "click" and action.get("label", "").startswith("打开客服 · ")
                opened = []
                if contact:
                    page.on("popup", opened.append)
                try:
                    label = session.surface.move(page, args, hint, session.url)
                    if contact:
                        allowed = (
                            {"chat.jd.com", "jdcs.jd.com"}
                            if "passport.jd.com" in platform.login_hosts
                            else {"webww.taobao.com"}
                        )
                        for _ in range(12):
                            target = opened[-1] if opened else page
                            parsed = urlsplit(target.url)
                            if parsed.scheme == "https" and parsed.netloc in allowed:
                                session.target = tab_id(target.context, target)
                                session.kind = "客服入口"
                                session.url = target.url
                                break
                            page.wait_for_timeout(250)
                finally:
                    if contact:
                        page.remove_listener("popup", opened.append)
            elif op in {"scroll_down", "scroll_up"} and session.kind == "订单列表":
                page.mouse.wheel(0, 650 if op == "scroll_down" else -650)
                label = "滚动订单列表"
            else:
                raise StaleView("没有可用的授权入口，请重新观察。")
        # 导航已提交，下一次观察读取实际页面，无需等待整页资源。
        feedback = session.surface.feedback if op == "hover" or label.startswith("筛选 · ") else ""
        verb = {"hover": "悬停", "click": "点击"}.get(op, "操作")
        return dict(
            ok=True,
            action_label=label,
            feedback=feedback,
            summary=f"{verb}「{label}」。" + (feedback or "请核对页面结果。"),
        )
