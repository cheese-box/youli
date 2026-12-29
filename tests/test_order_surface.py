from dataclasses import replace

from app.agent.order_surface import Surface, search_allowed
from app.agent.platforms import PLATFORMS
from tests.test_m1 import SETTINGS, ScriptedModel, app_client, approve, begin, decision, plan


def test_order_search_scope():
    assert search_allowed("联想拯救者", "拯救者")
    assert not search_allowed("12345678", "1234")
    assert not search_allowed("耳机", "手机")
    assert not search_allowed("验证码1234", "验证码")


def test_long_page_is_readable_without_filtering():
    class Page:
        url = "local"

        def evaluate(self, script, cfg):
            return dict(
                text="其他商品" * 5000 + "末尾订单",
                controls=[{"name": "取消订单"}],
                actions=[],
                top=0,
                end=900,
            )

    surface = Surface()
    surface.observe(Page(), {}, True, "耳机")
    assert "其他商品" in surface.current["document"]
    assert surface.parts == 2
    surface.move(Page(), {"operation": "read_next"}, "耳机")
    surface.observe(Page(), {}, True, "耳机")
    assert "末尾订单" in surface.current["document"]
    assert "取消订单" in surface.current["document"]
    assert surface.actions == []


def test_progress_extends_order_search_without_another_approval(tmp_path, monkeypatch):
    target = PLATFORMS["jd"].orders
    snap = "0000000000000001"
    observe = decision("observe_browser")
    model = ScriptedModel(
        [
            plan(target_url=target, order_hint="蓝牙耳机"),
            observe,
            decision("browser_action", operation="search", ref="e1000", text="耳机", snapshot=snap),
            observe,
            decision("browser_action", operation="scroll_down", snapshot=snap),
            observe,
            decision("finish", summary="已核对"),
        ]
    )
    calls = []

    def execute(platform, cid, rid, action, args, texts, check, *guards):
        assert check()["page_access"]
        calls.append(action)
        if action == "observe_browser":
            return dict(
                ok=True,
                page_type="订单列表",
                snapshot=snap,
                page_key=str(len(calls)),
                repeated=0,
                elements=[dict(operation="search", ref="e1000")],
            )
        return dict(ok=True, action_label=args["operation"])

    with app_client(
        tmp_path, model, settings=replace(SETTINGS, auto_platform=True, max_steps=4)
    ) as client:
        monkeypatch.setattr(client.app.state.agent.market, "execute", execute)
        item = approve(client, begin(client, "京东查找蓝牙耳机订单"))
        assert item["messages"][-1]["content"] == "已核对"
        assert len(item["approvals"]) == 1
        memory = model.contexts[-1]["order_memory"]
        assert memory["visited"] == 3 and memory["attempts"][0]["query"] == "耳机"
