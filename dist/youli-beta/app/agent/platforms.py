"""真实订单入口。只从用户本人提交的文字识别平台，不采用网页或模型生成的网址。"""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Platform:
    name: str
    orders: str
    login_hosts: tuple[str, ...]
    product_hosts: tuple[str, ...]
    pattern: str

    @property
    def scope(self):
        return ["订单列表与翻页", "匹配订单的详情", "定位客服入口"]

    def matches(self, url):
        actual = urlsplit(url)
        return (
            not actual.username
            and not actual.password
            and actual.scheme == "https"
            and actual.netloc == urlsplit(self.orders).netloc
            and actual.path == urlsplit(self.orders).path
        )


PLATFORMS = {
    "jd": Platform(
        "京东",
        "https://order.jd.com/center/list.action",
        ("passport.jd.com", "plogin.m.jd.com"),
        ("item.jd.com", "item.m.jd.com"),
        r"京东|(?<![a-z0-9])jd(?:\.com)?(?![a-z0-9])",
    ),
    "taobao": Platform(
        "淘宝 / 天猫",
        "https://buyertrade.taobao.com/trade/itemlist/list_bought_items.htm",
        ("login.taobao.com", "login.tmall.com"),
        ("item.taobao.com", "detail.tmall.com", "detail.tmall.hk"),
        r"淘宝|天猫|(?<![a-z0-9])(?:taobao|tmall)(?![a-z0-9])",
    ),
}

ADVICE = re.compile(
    r"(?:不必|别|不[用要]|无需)(?:自动)?(?:打开|查单|跳转|登录|访问|操作|查订单)"
    r"|(?:只|仅)(?:想|需|要)?(?:咨询|问|了解|分析|写|起草)|不在(?:京东|淘宝|天猫)买"
)
OTHER = re.compile(r"拼多多|抖音|快手|小红书|唯品会|苏宁易购|闲鱼|美团|饿了么|得物|亚马逊")


def route_order(messages):
    """按用户消息从新到旧解析。新的明确选择替代旧选择，是否查单由模型判断。"""
    if not messages or ADVICE.search(messages[0]):
        return ""
    for index, text in enumerate(messages):
        found = [k for k, v in PLATFORMS.items() if re.search(v.pattern, text, re.I)]
        if len(found) > 1 or (found and OTHER.search(text)):
            return "ambiguous"
        if OTHER.search(text):
            return "unsupported" if index == 0 else ""
        if found:
            return found[0]
    if re.search(r"查单|(?:打开|查|核对)(?:一下|我的)?订单", messages[0]):
        return "missing"
    return ""


def ask(text):
    return dict(action="ask_user", arguments={"question": text}, notice="")
