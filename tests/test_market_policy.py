"""真实平台工具的权限和数据边界，纯函数测试，不访问账号、网站或模型。"""

import pytest

from app.agent.order_browser import candidates, safe_link
from app.agent.platforms import PLATFORMS, route_order
from app.agent.provider import market_tools
from app.agent.visible_browser import headed

JD = PLATFORMS["jd"]
TB = PLATFORMS["taobao"]


def test_headless_not_interactive():
    assert not headed({"User-Agent": "HeadlessChrome/151"})
    assert not headed({"Browser": "HeadlessShell"})
    assert headed({"Browser": "Chrome/151", "User-Agent": "Chrome/151"})


def test_route_is_a_constraint():
    assert route_order(["继续", "京东"]) == "jd"
    assert route_order(["天猫", "京东"]) == "taobao"
    assert route_order(["京东和淘宝"]) == "ambiguous"
    assert route_order(["只咨询，不要打开京东"]) == ""
    assert route_order(["已登录", "手机在淘宝买的"]) == "taobao"


@pytest.mark.parametrize(
    "link",
    [
        "http://details.jd.com/normal/item.action?orderid=12345678",
        "https://details.jd.com/order/cancel?orderid=12345678",
        "https://details.jd.com/normal/item.action?orderid=12345678&orderId=99999999",
        "https://details.jd.com/normal/item.action?orderid=12345678&orderid=99999999",
        "https://details.jd.com@other.example/normal/item.action?orderid=12345678",
    ],
)
def test_unapproved_navigation(link):
    assert safe_link(JD, link, "订单详情") is None


def test_route_parameters():
    url = "https://details.jd.com/normal/item.action?orderid=12345678"
    assert safe_link(JD, url + "&redirect=https://example.com", "订单详情") == url
    assert safe_link(TB, url, "订单详情") is None
    assert safe_link(JD, TB.orders + "?page=2", "下一页") is None
    assert safe_link(JD, JD.orders + "?page=2", "下一页") == JD.orders + "?page=2"
    assert not safe_link(JD, "https://chat.jd.com/send", "客服入口")


def test_order_disambiguation():
    rows = [{"titles": ["耳机"], "number": number} for number in ("12345678", "99995678")]
    assert len(candidates(rows, ["蓝牙耳机"], "耳机")) == 2
    assert not candidates(rows, ["耳机"], "电脑")
    matches = candidates(rows, ["订单号12345678"], "12345678")
    assert len(matches) == 1
    assert matches[0][0] == {"product": "耳机", "suffix": "5678"}


def test_model_permissions():
    context = dict(browser_mode="market", browser_state="initial", current_plan=None)
    assert "propose_plan" in market_tools(context)
    assert "observe_browser" not in market_tools(context)
    context.update(current_plan={"proposal": {}}, browser_state="approved")
    assert market_tools(context) == ["observe_browser"]
    context.update(browser_state="observed")
    assert "browser_action" in market_tools(context)
    assert "send_message" not in market_tools(context)
    context.update(browser_state="handoff")
    assert market_tools(context) == ["ask_user"]
