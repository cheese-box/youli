"""检查真实运行时和业务库的授权边界。无需平台账号和模型密钥。"""

import time
from dataclasses import replace

import pytest

from app.agent.order_browser import candidates
from app.agent.platforms import PLATFORMS
from app.agent.repository import FOLLOWUPS, RunStopped
from tests.test_m1 import (
    SETTINGS,
    TARGET,
    FakeBrowser,
    ScriptedModel,
    app_client,
    approve,
    begin,
    decision,
    plan,
    settle,
)

OBSERVE = decision("observe_browser")
ASK = decision("ask_user", question="请补充订单尾号")
JD = PLATFORMS["jd"]
MARKET = replace(SETTINGS, auto_platform=True)


def reply(client, item, text=None):
    path = "/api/agent/conversations/" + item["id"]
    result = client.post(
        path + ("/messages" if text else "/retry"), json={"message": text} if text else {}
    )
    assert result.status_code == 202, result.text
    return settle(client, item["id"])


def test_supplement_after_restart_and_no_stale_resume(tmp_path):
    with app_client(tmp_path, ScriptedModel([plan(), OBSERVE, ASK])) as client:
        item = approve(client, begin(client))
        rid = item["active_run_id"]
        grant = item["paused_plan"]
        assert item["pending"] is None
        with pytest.raises(RunStopped):
            client.app.state.agent.repo.reserve(rid, 4, "observe_browser", {}, TARGET)
    model = ScriptedModel([ASK, decision("finish", summary="已核对")])
    with app_client(tmp_path, model) as client:
        continued = reply(client, item, "尾号1234")
        assert continued["active_run_id"] == rid
        assert continued["paused_plan"] == grant
        assert model.contexts[0]["resuming_plan"]
        assert model.contexts[0]["latest_user_message"] == "尾号1234"
        assert client.app.state.agent.submit(item["id"], expected=(rid, 3)) is None
        done = reply(client, continued)
        assert done["active_run_id"] == rid and not done["paused_plan"]
        assert [r["id"] for r in done["receipts"]] == [f"{rid}:{n}" for n in [2, 4, 6]]
        assert len(done["approvals"]) == 1 and done["approvals"][0]["status"] == "revoked"


@pytest.mark.parametrize("action", ["expired", "stop", "change"])
def test_old_permission_cannot_resume(tmp_path, action):
    now = [1000]
    with app_client(
        tmp_path, ScriptedModel([plan(), OBSERVE, ASK, plan()]), clock=lambda: now[0]
    ) as client:
        item = approve(client, begin(client))
        rid = item["active_run_id"]
        if action == "expired":
            now[0] += 4000
        elif action == "stop":
            assert reply(client, item, "停止任务")["status"] == "stopped"
        new = reply(client, item, "改为换货" if action == "change" else "尾号1234")
        assert new["pending"]["kind"] == "plan" and new["active_run_id"] != rid
        assert new["approvals"][0]["status"] == "revoked"
        assert len(new["receipts"]) == 1


def test_login_auto_resume_without_new_plan(tmp_path, monkeypatch):
    model = ScriptedModel([plan(target_url=JD.orders), OBSERVE, decision("finish", summary="完成")])
    with app_client(tmp_path, model, settings=MARKET) as client:
        market = client.app.state.agent.market
        calls = []

        def execute(platform, cid, rid, action, args, texts, check, *guards):
            calls.append((rid, action, check()["access"]))
            if len(calls) == 1:
                market.logins[rid] = ("local", "tab", platform, JD.orders)
                return dict(ok=True, requires_human=True, resume_orders=True, page_type="等待登录")
            return dict(ok=True, page_type="订单列表")

        monkeypatch.setattr(market, "execute", execute)
        monkeypatch.setattr(market, "login_complete", lambda watch: True)
        item = approve(client, begin(client, "京东查单"))
        assert item["paused_plan"]
        deadline = time.monotonic() + 6
        while len(calls) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        done = settle(client, item["id"])
        assert calls == [(item["active_run_id"], "observe_browser", "market_readonly")] * 2
        assert len(done["approvals"]) == 1 and done["messages"][-1]["content"] == "完成"


@pytest.mark.parametrize("change", ["same", "other", "no_reply", "commitment"])
def test_automatic_only_same_verified_recipient_after_reply(tmp_path, change):
    class ConversationBrowser(FakeBrowser):
        def observe(self, cid):
            view = super().observe(cid)
            seller = "乙店" if self.sent and change == "other" else "甲店"
            msg = "已登记" if self.sent and change != "no_reply" else "您好"
            return dict(
                view, page_type="客服会话", text=f"订单号：123456\n店铺：{seller}\n客服：{msg}"
            )

    second = "同意和解" if change == "commitment" else FOLLOWUPS[0]
    browser = ConversationBrowser()
    model = ScriptedModel(
        [
            plan(),
            OBSERVE,
            decision("send_message", text="申请售后"),
            ASK,
            decision("send_message", text=second),
        ]
    )
    with app_client(tmp_path, model, browser) as client:
        first = approve(client, begin(client))
        assert first["pending"]["kind"] == "message" and not browser.sent
        paused = approve(client, first)
        assert browser.sent == ["申请售后"]
        item = reply(client, paused, "尾号3456")
        resumed = next(ctx for ctx in model.contexts if ctx["resuming_plan"])
        assert resumed["current_plan"]["uses"] == 1
        assert item["approvals"][0]["uses"] == (2 if change == "same" else 1)
        if change == "same":
            assert item["pending"] is None
            assert browser.sent == ["申请售后", second]
            assert item["approvals"][-1]["proposal"]["automatic"]
        else:
            assert item["pending"]["kind"] == "message"
            assert browser.sent == ["申请售后"]


def test_supplement_only_narrows_original_matches():
    rows = [
        {"titles": ["耳机"], "number": "12345678"},
        {"titles": ["耳机"], "number": "12349999"},
        {"titles": ["电脑"], "number": "99999999"},
    ]
    assert len(candidates(rows, [], "耳机", "尾号9999")) == 1
    assert not candidates(rows, [], "耳机", "订单号99999999")
    assert not candidates(rows, [], "耳机", "尾号0000")


@pytest.mark.parametrize("autonomous", [False, True])
def test_market_contact_first_confirmation_and_followup(tmp_path, monkeypatch, autonomous):
    model = ScriptedModel(
        [
            plan(target_url=JD.orders, open_contact=True, allow_messages=True, message_limit=2),
            OBSERVE,
            decision("send_message", text="请核实退货流程"),
            OBSERVE,
            decision("send_message", text=FOLLOWUPS[1]),
            OBSERVE,
            decision("finish", summary="已核对"),
        ]
    )
    sent = []

    def execute(platform, cid, rid, action, args, texts, check, navigate, capture, effect):
        assert check()["access"] == "market_contact"
        if action == "send_message":
            with effect() as approved:
                assert approved["recipient_id"] == "order-contact"
                sent.append(approved["text"])
            return dict(ok=True, summary="已点击")
        return dict(
            ok=True,
            page_type="客服会话",
            recipient_id="order-contact",
            recipient="甲店",
            reply="请提交材料" if sent else "您好",
        )

    with app_client(
        tmp_path, model, settings=replace(MARKET, autonomous_contact=autonomous)
    ) as client:
        monkeypatch.setattr(client.app.state.agent.market, "execute", execute)
        first = approve(client, begin(client, "请联系京东商家办理退货"))
        if autonomous:
            assert first["pending"] is None
            assert first["approvals"][1]["proposal"]["automatic"]
            done = first
        else:
            assert first["pending"]["kind"] == "message" and not sent
            assert first["pending"]["proposal"]["recipient"] == "甲店"
            done = approve(client, first)
        assert sent == ["请核实退货流程", FOLLOWUPS[1]]
        assert done["approvals"][0]["uses"] == 2
        assert done["pending"] is None and done["messages"][-1]["content"] == "已核对"


def test_market_readonly_never_sends(tmp_path, monkeypatch):
    model = ScriptedModel(
        [
            plan(target_url=JD.orders, open_contact=True),
            OBSERVE,
            decision("send_message", text="请退款"),
        ]
    )
    actions = []

    def execute(platform, cid, rid, action, args, texts, check, *guards):
        assert check()["access"] == "market_readonly"
        actions.append(action)
        return dict(ok=True, page_type="客服入口")

    with app_client(tmp_path, model, settings=MARKET) as client:
        monkeypatch.setattr(client.app.state.agent.market, "execute", execute)
        item = approve(client, begin(client, "查找京东客服入口"))
        assert actions == ["observe_browser"] and item["pending"] is None
        assert item["status"] == "error" and "拦截" in item["error"]


def test_login_return_is_bound_to_original_tab(monkeypatch):
    from app.agent.order_browser import MarketBrowser

    watch = ("http://localhost:9222", "original", JD, JD.orders)
    tab = dict(type="page", id="other", url=JD.orders)

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return [tab]

    monkeypatch.setattr("app.agent.order_browser.httpx.get", lambda *a, **kw: Response())
    assert not MarketBrowser.login_complete(watch)
    tab.update(id="original", url="https://www.jd.com.example/")
    assert not MarketBrowser.login_complete(watch)
    tab.update(url="https://www.jd.com/")
    assert MarketBrowser.login_complete(watch)
    tab.update(url=JD.orders)
    assert MarketBrowser.login_complete(watch)


def test_wait_for_reply_checks_recipient_and_never_resends(monkeypatch):
    from app.agent.order_browser import Session, observe_after_send

    old = dict(recipient_id="one", reply="您好")
    session = Session("tab", "https://chat.jd.com/", pending_reply=old)
    waits = []

    class Page:
        def wait_for_timeout(self, ms):
            waits.append(ms)

    monkeypatch.setattr("app.agent.order_browser.chat_view", lambda p, s: old)
    paused = observe_after_send(Page(), session, lambda: None, old)
    assert paused["waiting_reply"] and session.pending_reply == old and len(waits) == 10
    result = observe_after_send(Page(), session, lambda: None, dict(old, reply="已登记"))
    assert result["reply"] == "已登记" and not session.pending_reply
    session.pending_reply = old
    blocked = observe_after_send(Page(), session, lambda: None, dict(old, recipient_id="other"))
    assert blocked["requires_human"] and "reply" not in blocked


def test_rejecting_draft_allows_editing_under_existing_plan(tmp_path):
    model = ScriptedModel(
        [
            plan(),
            OBSERVE,
            decision("send_message", text="原稿"),
            decision("send_message", text="新稿"),
        ]
    )
    browser = FakeBrowser()
    with app_client(tmp_path, model, browser) as client:
        first = approve(client, begin(client))
        edited = reply(client, approve(client, first, False), "请修改措辞")
        assert first["active_run_id"] == edited["active_run_id"]
        assert edited["pending"]["proposal"]["text"] == "新稿"
        assert len([a for a in edited["approvals"] if a["kind"] == "plan"]) == 1
        assert not browser.sent
