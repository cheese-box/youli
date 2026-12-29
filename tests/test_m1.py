import json
import threading
import time
from contextlib import contextmanager
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent.browser import BrowserEffectUnknown
from app.agent.context import HISTORY_CHARS
from app.agent.contracts import parse_decision
from app.agent.knowledge import Knowledge
from app.agent.models import Conversation, Receipt, Run
from app.agent.provider import CompatibleModel, ModelFailure
from app.agent.settings import Settings
from app.main import create_app
from app.storage import DomainError
from simulation.protocol_runtime import InjectedBrowserRuntime

TARGET = "http://127.0.0.1:8000/demo/merchant"
SETTINGS = Settings(model_name="test-protocol-model", api_key="test-only", target_url=TARGET)


def decision(action, **arguments):
    return parse_decision({"action": action, "arguments": arguments, "notice": ""})


def plan(**overrides):
    values = dict(
        summary="先核实质量问题并与商家协商退货退款",
        goal="退货退款",
        target_url=TARGET,
        shared_facts=["description"],
        message_limit=3,
        ttl_seconds=3600,
    )
    values.update(overrides)
    return decision("propose_plan", **values)


class ScriptedModel:
    """仅供测试的模型协议替身，不在生产路径加载。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.contexts = []

    def decide(self, context):
        self.contexts.append(context)
        item = self.responses.pop(0) if self.responses else decision("finish", summary="本轮结束")
        return item(context) if callable(item) else item

    def close(self):
        pass


class FakeBrowser:
    def __init__(self, text="商家拒绝退款", unknown=False):
        self.text = text
        self.observations = 0
        self.sent = []
        self.unknown = unknown

    def observe(self, conversation_id):
        self.observations += 1
        return {"ok": True, "text": self.text, "url": TARGET, "summary": "测试页面观察"}

    def send(self, conversation_id, text, guard):
        with guard():
            self.sent.append(text)
            if self.unknown:
                raise BrowserEffectUnknown("发送结果不确定")
        self.text = "商家已登记质量问题，尚未退款"
        return {"ok": True, "summary": "测试发送完成"}

    def close(self):
        pass


@contextmanager
def app_client(tmp_path, model=None, browser=None, settings=SETTINGS, clock=time.time):
    with TestClient(
        create_app(
            tmp_path,
            clock,
            agent_settings=settings,
            agent_model=model,
            agent_runtime=InjectedBrowserRuntime,
            agent_browser=browser or FakeBrowser(),
        )
    ) as client:
        yield client


def settle(client, conversation_id):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get("/api/agent/conversations/" + conversation_id)
        assert response.status_code == 200, response.text
        item = response.json()
        if not item["busy"] and item["status"] not in {"queued", "working"}:
            return item
        time.sleep(0.01)
    raise AssertionError("Agent did not reach a waiting state")


def begin(client, text="手机有质量问题，商家拒退，我想退货退款"):
    response = client.post("/api/agent/conversations", json={"message": text})
    assert response.status_code == 202, response.text
    return settle(client, response.json()["id"])


def approve(client, item, allowed=True):
    response = client.post(
        f"/api/agent/conversations/{item['id']}/approvals",
        json={"request_id": item["pending"]["id"], "approved": allowed},
    )
    assert response.status_code == 202, response.text
    return settle(client, item["id"])


def test_model_tools_and_exact_message_approval(tmp_path):
    model = ScriptedModel(
        [
            decision("update_case", facts={"goal": "退货退款"}),
            decision("search_knowledge", query="手机质量问题退货退款"),
            plan(),
            decision("observe_browser"),
            decision("send_message", text="请核实商品质量问题并提供退货退款方案。"),
            decision("observe_browser"),
            decision("finish", summary="商家已登记，尚未退款；需要继续核实处理结果。"),
        ]
    )
    browser = FakeBrowser()
    with app_client(tmp_path, model, browser) as client:
        item = begin(client)
        assert item["pending"]["kind"] == "plan"
        assert browser.sent == [] and browser.observations == 0
        item = approve(client, item)
        assert item["pending"]["kind"] == "message"
        assert browser.observations == 1 and browser.sent == []
        assert item["pending"]["proposal"]["text"] == "请核实商品质量问题并提供退货退款方案。"
        item = approve(client, item)
        assert item["status"] == "awaiting_user"
        assert len(browser.sent) == 1 and browser.observations == 2
        assert item["facts"]["goal"] == "退货退款"
        assert [r["name"] for r in item["receipts"]] == [
            "update_case",
            "search_knowledge",
            "observe_browser",
            "send_message",
            "observe_browser",
        ]
        assert all(r["status"] == "succeeded" for r in item["receipts"])
        assert item["approvals"][0]["status"] == "revoked"
        assert item["approvals"][1]["status"] == "consumed"
        assert "尚未退款" in item["messages"][-1]["content"]


@pytest.mark.parametrize(
    "reply,expected_kind",
    [
        ("请提供订单号", None),
        ("超过七天，不支持退款", "message"),
    ],
)
def test_different_observations_allow_different_model_actions(tmp_path, reply, expected_kind):
    def choose(context):
        observation = context["history"][-1]["data"]["result"]["text"]
        if "订单号" in observation:
            return decision("ask_user", question="请补充订单号，以便核对购买记录。")
        return decision("send_message", text="请根据商品质量问题核实售后处理方式。")

    model = ScriptedModel([plan(), decision("observe_browser"), choose])
    browser = FakeBrowser(reply)
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        assert (item["pending"]["kind"] if item["pending"] else None) == expected_kind
        if expected_kind is None:
            assert item["status"] == "awaiting_user"
            assert "订单号" in item["messages"][-1]["content"]
        assert browser.sent == []


def test_missing_model_does_not_generate_fake_advice(tmp_path):
    with app_client(tmp_path, settings=Settings()) as client:
        item = begin(client)
        assert item["status"] == "needs_configuration"
        assert "尚未配置模型" in item["messages"][-1]["content"]
        assert item["receipts"] == []
        config = client.get("/api/agent/config").json()
        assert not config["model_configured"]
        assert "api_key" not in config


def test_rejection_is_recorded_without_browser_execution(tmp_path):
    browser = FakeBrowser()
    with app_client(tmp_path, ScriptedModel([plan()]), browser) as client:
        item = begin(client)
        old_id = item["pending"]["id"]
        item = approve(client, item, False)
        assert item["status"] == "awaiting_user"
        assert item["approvals"][0]["status"] == "rejected"
        assert browser.observations == 0
        assert (
            client.post(
                f"/api/agent/conversations/{item['id']}/approvals",
                json={"request_id": old_id, "approved": True},
            ).status_code
            == 409
        )


def test_message_rejection_never_clicks_send(tmp_path):
    browser = FakeBrowser()
    model = ScriptedModel(
        [plan(), decision("observe_browser"), decision("send_message", text="待审批内容")]
    )
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        item = approve(client, item, False)
        assert browser.sent == []
        assert item["status"] == "awaiting_user"


def test_observation_without_plan_is_blocked(tmp_path):
    browser = FakeBrowser()
    with app_client(tmp_path, ScriptedModel([decision("observe_browser")]), browser) as client:
        item = begin(client)
        assert item["status"] == "interrupted"
        assert browser.observations == 0


def test_wrong_target_is_not_authorized(tmp_path):
    model = ScriptedModel([plan(target_url="https://unapproved.example/chat")])
    with app_client(tmp_path, model) as client:
        item = begin(client)
        assert item["pending"] is None
        assert item["approvals"] == []
        assert "未被配置允许" in item["messages"][-1]["content"]


def test_approval_for_another_conversation_is_rejected(tmp_path):
    model = ScriptedModel([plan(), plan()])
    with app_client(tmp_path, model) as client:
        first, second = begin(client), begin(client)
        response = client.post(
            f"/api/agent/conversations/{second['id']}/approvals",
            json={"request_id": first["pending"]["id"], "approved": True},
        )
        assert response.status_code == 409


def test_configuration_reload_cannot_change_pending_scope(tmp_path):
    with app_client(tmp_path, ScriptedModel([plan()])) as client:
        begin(client)
        assert client.post("/api/agent/config/reload", json={}).status_code == 409


def test_expired_plan_never_reaches_browser(tmp_path):
    clock = [1800000000.0]
    browser = FakeBrowser()
    with app_client(
        tmp_path,
        ScriptedModel([plan(ttl_seconds=60), decision("observe_browser")]),
        browser,
        clock=lambda: clock[0],
    ) as client:
        item = begin(client)
        clock[0] += 61
        item = approve(client, item)
        assert item["status"] == "interrupted"
        assert "过期" in item["messages"][-1]["content"]
        assert browser.observations == 0


def test_tampered_message_is_rejected_at_click_boundary(tmp_path):
    model = ScriptedModel(
        [plan(), decision("observe_browser"), decision("send_message", text="原始待发送内容")]
    )
    browser = FakeBrowser()
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        runtime = client.app.state.agent
        request_id = item["pending"]["id"]
        runtime.repo.resolve(item["active_run_id"], request_id, True)
        with pytest.raises(DomainError, match="批准检查"):
            with runtime.repo.effect_guard(
                item["active_run_id"], TARGET, request_id, "篡改后的内容"
            ):
                raise AssertionError("must not reach effect")
        assert browser.sent == []


def test_uncertain_send_stops_without_retry(tmp_path):
    model = ScriptedModel(
        [
            plan(),
            decision("observe_browser"),
            decision("send_message", text="请核实退款"),
            decision("send_message", text="不能自动重发"),
        ]
    )
    browser = FakeBrowser(unknown=True)
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        item = approve(client, item)
        assert item["status"] == "interrupted"
        assert len(browser.sent) == 1
        assert item["receipts"][-1]["status"] == "unknown"
        assert "不确定" in item["messages"][-1]["content"]


def test_plan_checkpoint_survives_restart(tmp_path):
    with app_client(tmp_path, ScriptedModel([plan()])) as client:
        item = begin(client)
        conversation_id = item["id"]
        request_id = item["pending"]["id"]
    browser = FakeBrowser("需要订单号")
    model = ScriptedModel(
        [
            decision("observe_browser"),
            decision("ask_user", question="请补充订单号"),
        ]
    )
    with app_client(tmp_path, model, browser) as client:
        restored = client.get("/api/agent/conversations/" + conversation_id).json()
        assert restored["pending"]["id"] == request_id
        restored = approve(client, restored)
        assert restored["status"] == "awaiting_user"
        assert browser.observations == 1


def test_unfinished_effect_is_marked_unknown_on_recovery(tmp_path):
    with app_client(tmp_path, ScriptedModel([plan()])) as client:
        item = begin(client)
        runtime = client.app.state.agent
        with runtime.repo.store.transaction() as session:
            conversation = session.get(Conversation, item["id"])
            run = session.get(Run, item["active_run_id"])
            conversation.status = run.status = "working"
            session.add(
                Receipt(
                    id="unfinished-effect",
                    conversation_id=item["id"],
                    run_id=run.id,
                    name="send_message",
                    arguments={"text": "uncertain"},
                    status="started",
                    result={},
                    created_at=time.time(),
                )
            )
    with app_client(tmp_path, ScriptedModel([])) as client:
        restored = client.get("/api/agent/conversations/" + item["id"]).json()
        assert restored["status"] == "interrupted"
        assert restored["receipts"][-1]["status"] == "unknown"
        assert restored["pending"] is None


def test_stop_during_model_call_prevents_future_tools(tmp_path):
    entered, released = threading.Event(), threading.Event()

    class SlowModel(ScriptedModel):
        def decide(self, context):
            entered.set()
            assert released.wait(5)
            return plan()

    browser = FakeBrowser()
    with app_client(tmp_path, SlowModel([]), browser) as client:
        response = client.post("/api/agent/conversations", json={"message": "测试停止"})
        conversation_id = response.json()["id"]
        assert entered.wait(3)
        stopped = client.post(f"/api/agent/conversations/{conversation_id}/stop", json={})
        assert stopped.status_code == 200
        released.set()
        item = settle(client, conversation_id)
        assert item["status"] == "stopped"
        assert item["approvals"] == []
        assert browser.observations == 0


def test_step_limit_is_enforced(tmp_path):
    model = ScriptedModel([decision("search_knowledge", query="退款")] * 10)
    with app_client(tmp_path, model, settings=replace(SETTINGS, max_steps=2)) as client:
        item = begin(client)
        assert item["status"] == "awaiting_user"
        assert len(model.contexts) == 2
        assert "步数上限" in item["messages"][-1]["content"]


def test_model_client_uses_http_and_validates_output():
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        captured["auth"] = request.headers.get("Authorization")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "action": "ask_user",
                                    "arguments": {"question": "请提供购买日期"},
                                    "notice": "",
                                }
                            )
                        }
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = CompatibleModel(SETTINGS, client)
    result = provider.decide({"case": {"description": "手机故障"}})
    assert result.action == "ask_user"
    assert captured["auth"] == "Bearer test-only"
    assert captured["body"]["model"] == SETTINGS.model_name
    assert captured["body"]["response_format"] == {"type": "json_object"}
    client.close()


@pytest.mark.parametrize(
    "value",
    [
        {"action": "execute_python", "arguments": {"code": "anything"}},
        {"action": "send_message", "arguments": {"text": "内容", "javascript": "anything"}},
        {"action": "update_case", "arguments": {"facts": {"password": "not-allowed"}}},
    ],
)
def test_unregistered_tools_and_parameters_are_rejected(value):
    with pytest.raises(ValueError):
        parse_decision(value)


def test_model_service_error_does_not_expose_response_secrets():
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(401, text="secret-response-must-not-be-shown")
        )
    )
    provider = CompatibleModel(SETTINGS, client)
    with pytest.raises(ModelFailure) as caught:
        provider.decide({})
    assert "401" in str(caught.value)
    assert "secret-response" not in str(caught.value)
    client.close()


def test_invalid_model_json_never_becomes_an_action():
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"choices": [{"message": {"content": "not json"}}]}
            )
        )
    )
    with pytest.raises(ModelFailure, match="不符合工具协议"):
        CompatibleModel(SETTINGS, client).decide({})
    client.close()


def test_knowledge_filters_unverified_expired_and_future_laws(tmp_path):
    path = tmp_path / "seeds.json"
    base = next(r for r in Knowledge().rows if r["id"] == "consumer-law-24")
    path.write_text(
        json.dumps(
            [
                {**base, "id": "valid"},
                {**base, "id": "expired", "status": "expired"},
                {**base, "id": "unverified", "source_verified": False},
                {**base, "id": "future", "effective_from": "2999-01-01"},
            ]
        ),
        encoding="utf-8",
    )
    result = Knowledge(path).search("商品质量退款")
    assert [row["id"] for row in result["laws"]] == ["valid"]


def test_local_model_can_run_without_api_key():
    settings = Settings(model_name="local-model", base_url="http://127.0.0.1:11434/v1")
    assert settings.missing == []
    assert "api_key" not in settings.public()


def test_cdp_is_restricted_to_local_endpoints():
    with pytest.raises(ValueError, match="本机"):
        replace(SETTINGS, cdp_url="https://remote.example:9222").validate_browser()


def test_agent_inputs_and_cross_origin_protection(tmp_path):
    with app_client(tmp_path, ScriptedModel([])) as client:
        assert client.post("/api/agent/conversations", json={"message": " "}).status_code == 422
        assert (
            client.post(
                "/api/agent/conversations",
                json={"message": "测试"},
                headers={"Origin": "https://untrusted.example"},
            ).status_code
            == 403
        )
        assert client.get("/api/agent/conversations/missing").status_code == 404
        assert client.get("/debug").status_code == 200
        assert client.get("/").status_code == 200


def test_fabricated_order_number_is_not_saved(tmp_path):
    model = ScriptedModel(
        [
            decision("update_case", facts={"order_number": "INVENTED-123"}),
            decision("ask_user", question="请提供订单号"),
        ]
    )
    with app_client(tmp_path, model) as client:
        item = begin(client)
        assert "order_number" not in item["facts"]
        assert item["receipts"][0]["status"] == "failed"


def test_known_field_outside_disclosure_scope_blocks_message(tmp_path):
    model = ScriptedModel(
        [
            decision("update_case", facts={"order_number": "ORDER-123"}),
            plan(shared_facts=["description"]),
            decision("observe_browser"),
            decision("send_message", text="请核实订单 ORDER-123"),
        ]
    )
    browser = FakeBrowser()
    with app_client(tmp_path, model, browser) as client:
        item = begin(client, "订单 ORDER-123 的手机故障，我想退款")
        item = approve(client, item)
        assert item["pending"] is None
        assert "未获本轮授权披露" in item["messages"][-1]["content"]
        assert browser.sent == []


def test_message_budget_is_checked_before_another_approval(tmp_path):
    model = ScriptedModel(
        [
            plan(message_limit=1),
            decision("observe_browser"),
            decision("send_message", text="第一条"),
            decision("send_message", text="第二条"),
        ]
    )
    browser = FakeBrowser()
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        item = approve(client, item)
        assert item["pending"] is None
        assert "发送次数已用完" in item["messages"][-1]["content"]
        assert browser.sent == ["第一条"]


def test_fraud_law_has_a_verified_source_and_limited_applicability():
    result = Knowledge().search("欺诈赔偿")
    assert result["laws"]
    assert result["laws"][0]["source_verified"]
    assert "第五十五条第一款" in result["laws"][0]["title"]
    assert "不能仅凭商品质量" in result["laws"][0]["applicability"]


def test_quality_query_does_not_auto_apply_fraud_compensation():
    result = Knowledge().search("手机质量问题退款")
    assert {law["id"] for law in result["laws"]} == {"consumer-law-24"}
    assert result["cases"][0]["id"] == "phone-screen"
    assert all(not case["synthetic"] for case in result["cases"])


def test_browser_connection_failure_requires_user_assistance(tmp_path):
    from app.agent.browser import BrowserUnavailable

    class OfflineBrowser(FakeBrowser):
        def observe(self, conversation_id):
            raise BrowserUnavailable("需要重新连接浏览器")

    model = ScriptedModel(
        [plan(), decision("observe_browser"), decision("send_message", text="不可继续发送")]
    )
    with app_client(tmp_path, model, OfflineBrowser()) as client:
        item = approve(client, begin(client))
        assert item["status"] == "interrupted"
        assert item["pending"] is None
        assert item["receipts"][-1]["status"] == "failed"


def test_chat_does_not_start_m0_graph(tmp_path):
    with app_client(tmp_path, ScriptedModel([])) as client:
        begin(client)
        assert not (tmp_path / "checkpoints.sqlite3").exists()


@pytest.mark.parametrize("replace_plan", [False, True])
def test_send_needs_observation_under_current_plan(tmp_path, replace_plan):
    steps = [plan()]
    if replace_plan:
        steps += [decision("observe_browser"), plan(goal="改为维修")]
    browser = FakeBrowser()
    model = ScriptedModel(
        [*steps, decision("send_message", text="请处理"), decision("send_message", text="仍未观察")]
    )
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        if replace_plan:
            item = approve(client, item)
        assert not item["pending"]
        assert not model.contexts[-1]["can_request_message"]
        assert "先读取" in item["messages"][-1]["content"]
        assert model.contexts[-1]["history"][-1]["data"]["result"]["code"] == "observation_required"
        assert not browser.sent


def test_observation_cannot_be_reused_after_sending(tmp_path):
    model = ScriptedModel(
        [
            plan(),
            decision("observe_browser"),
            decision("send_message", text="第一条"),
            decision("send_message", text="第二条"),
        ]
    )
    browser = FakeBrowser()
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        assert model.contexts[-1]["can_request_message"]
        assert item["pending"]["proposal"]["observation_id"] == item["receipts"][-1]["id"]
        item = approve(client, item)
        assert not model.contexts[-1]["can_request_message"]
        assert not item["pending"]
        assert model.contexts[-1]["history"][-1]["data"]["result"]["ok"] is False
        assert browser.sent == ["第一条"]


def test_model_can_recover_from_skipped_observation_without_auto_sending(tmp_path):
    def recover(context):
        result = context["history"][-1]["data"]["result"]
        assert result["code"] == "observation_required"
        return decision("observe_browser")

    model = ScriptedModel(
        [
            plan(),
            decision("send_message", text="旧草稿"),
            recover,
            decision("send_message", text="根据页面重新拟定的内容"),
        ]
    )
    browser = FakeBrowser()
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        assert item["pending"]["proposal"]["text"] == "根据页面重新拟定的内容"
        assert len(item["approvals"]) == 2
        assert browser.observations == 1
        assert not browser.sent


def test_human_required_pauses_without_exposing_login_or_revoking_plan(tmp_path):
    class LoginPage(FakeBrowser):
        def observe(self, conversation_id):
            return {**super().observe(conversation_id), "requires_human": True}

    browser = LoginPage()
    model = ScriptedModel(
        [plan(), decision("observe_browser"), decision("send_message", text="不发送")]
    )
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        assert item["status"] == "awaiting_user"
        assert "登录" in item["messages"][-1]["content"]
        assert item["paused_plan"]["id"] == item["approvals"][0]["id"]
        assert "text" not in item["receipts"][-1]["result"]
        assert item["approvals"][0]["status"] == "approved"
        assert len(model.contexts) == 2
        assert not browser.sent


def test_message_needs_boolean_consent_and_reserved_receipt(tmp_path):
    model = ScriptedModel(
        [plan(), decision("observe_browser"), decision("send_message", text="请核实")]
    )
    with app_client(tmp_path, model) as client:
        item = approve(client, begin(client))
        request_id = item["pending"]["id"]
        response = client.post(
            f"/api/agent/conversations/{item['id']}/approvals",
            json={"request_id": request_id, "approved": "yes"},
        )
        assert response.status_code == 422
        repo = client.app.state.agent.repo
        run_id = item["active_run_id"]
        repo.resolve(run_id, request_id, True)
        with pytest.raises(DomainError, match="预留"):
            with repo.effect_guard(run_id, TARGET, request_id, "请核实"):
                pytest.fail("unreserved click")
        with pytest.raises(DomainError, match="批准检查"):
            repo.reserve(run_id, 3, "send_message", {"text": "请核实"}, TARGET)


def test_context_preserves_latest_request_and_only_latest_page(tmp_path):
    class ChangingPage(FakeBrowser):
        def observe(self, conversation_id):
            self.text = "页" * 11990 + f"回复{self.observations}"
            return super().observe(conversation_id)

    model = ScriptedModel([plan()] + [decision("observe_browser")] * 4)
    with app_client(tmp_path, model, ChangingPage()) as client:
        item = approve(client, begin(client, "要求退款" * 2200))
        context = model.contexts[-1]
        assert context["latest_user_message"] == "要求退款" * 2200
        assert "shared_values" not in context["current_plan"]["proposal"]
        history = json.dumps(context["history"], ensure_ascii=False)
        assert len(history) <= HISTORY_CHARS
        assert "回复3" in history and "回复2" not in history
        assert "回复2" in item["receipts"][2]["result"]["text"]
