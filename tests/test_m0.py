from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.storage import DomainError


class Clock:
    def __init__(self):
        self.now = 1800000000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def client(tmp_path, clock):
    with TestClient(create_app(tmp_path, clock)) as api:
        yield api


def new_round(client, obstacle="captcha"):
    response = client.post(
        "/api/cases",
        json={
            "title": "手机屏幕故障",
            "description": "购买手机后发现屏幕故障，商家拒退。",
            "goal": "退货退款",
        },
    )
    assert response.status_code == 201
    case_id = response.json()["id"]
    response = client.post(f"/api/cases/{case_id}/rounds", json={"obstacle": obstacle})
    assert response.status_code == 201
    return case_id, response.json()


def transition(client, task, action, body, expected=200):
    response = client.post(f"/api/rounds/{task['id']}/{action}", json=body)
    assert response.status_code == expected, response.text
    return response.json()


def actions(task):
    return [event for event in task["events"] if event["kind"] == "action_executed"]


def test_acceptance_cycle_and_rejection_history(client):
    case_id, task = new_round(client)
    assert task["status"] == "awaiting_approval"
    assert task["pending"]["kind"] == "approval"
    assert actions(task) == []
    task = transition(client, task, "decision", {"approved": True})
    assert task["status"] == "paused"
    assert task["pending"]["kind"] == "takeover"
    assert [e["details"]["action"]["kind"] for e in actions(task)] == ["inspect_page"]
    task = transition(client, task, "resume", {"note": "验证码已人工处理"})
    assert task["status"] == "awaiting_evaluation"
    assert len(actions(task)) == 2
    assert all(event["details"]["result"]["simulated"] for event in actions(task))
    task = transition(client, task, "evaluation", {"outcome": "unmet", "note": "商家拒退"})
    assert task["status"] == "replan_required"
    assert task["authorization"]["revoked_at"] is not None
    second = client.post(
        f"/api/cases/{case_id}/rounds",
        json={
            "message": "请再次核实质量问题并给出退款处理时间。",
            "obstacle": "none",
        },
    ).json()
    assert second["version"] == 2
    assert second["authorization"] is None
    second = transition(client, second, "decision", {"approved": False})
    assert second["status"] == "replan_required"
    assert second["authorization"]["decision"] == "rejected"
    assert actions(second) == []
    history = client.get(f"/api/cases/{case_id}").json()["rounds"]
    assert len(history) == 2
    assert (
        history[0]["plan"]["actions"][1]["payload"]["text"]
        != (history[1]["plan"]["actions"][1]["payload"]["text"])
    )


def test_stop_during_takeover_revokes_authorization(client):
    case_id, task = new_round(client)
    task = transition(client, task, "decision", {"approved": True})
    task = transition(client, task, "stop", {"note": "本轮方案不合适"})
    assert task["status"] == "replan_required"
    assert len(actions(task)) == 1
    assert task["pending"] is None
    assert task["authorization"]["revoked_at"] is not None
    next_round = client.post(f"/api/cases/{case_id}/rounds", json={}).json()
    assert next_round["status"] == "awaiting_approval"
    assert next_round["authorization"] is None


def test_completed_case_cannot_silently_restart(client):
    case_id, task = new_round(client, "none")
    task = transition(client, task, "decision", {"approved": True})
    assert task["status"] == "awaiting_evaluation"
    task = transition(client, task, "evaluation", {"outcome": "reached", "note": "已确认退款"})
    assert task["status"] == "completed"
    assert task["authorization"]["revoked_at"] is not None
    assert client.get(f"/api/cases/{case_id}").json()["status"] == "completed"
    assert client.post(f"/api/cases/{case_id}/rounds", json={}).status_code == 409


@pytest.mark.parametrize(
    "obstacle",
    [
        "captcha",
        "login_expired",
        "human_service",
        "unexpected_page",
    ],
)
def test_every_takeover_obstacle_stops_before_send(client, obstacle):
    _, task = new_round(client, obstacle)
    task = transition(client, task, "decision", {"approved": True})
    assert task["pending"]["kind"] == "takeover"
    assert len(actions(task)) == 1


def test_expiration_checked_again_on_resume(client, clock):
    _, task = new_round(client)
    task = transition(client, task, "decision", {"approved": True, "ttl_seconds": 10})
    clock.now += 10
    task = transition(client, task, "resume", {"note": "人工处理完成"})
    assert task["status"] == "paused"
    assert task["pending"]["kind"] == "authorization_block"
    assert "过期" in task["pause_reason"]
    assert len(actions(task)) == 1
    transition(client, task, "resume", {"note": "再次尝试"}, expected=409)
    task = transition(client, task, "stop", {})
    assert task["status"] == "replan_required"


@pytest.mark.parametrize(
    "scope,expected_count",
    [
        (["inspect_page"], 1),
        (["send_message"], 0),
    ],
)
def test_scope_cannot_be_bypassed(client, scope, expected_count):
    _, task = new_round(client, "none")
    task = transition(client, task, "decision", {"approved": True, "allowed_actions": scope})
    assert task["pending"]["kind"] == "authorization_block"
    assert len(actions(task)) == expected_count
    assert "范围" in task["pause_reason"]


def test_plan_change_invalidates_grant(client):
    _, task = new_round(client)
    task = transition(client, task, "decision", {"approved": True})
    store = client.app.state.workflow.store
    with store.transaction() as session:
        row = store.round(session, task["id"])
        changed = deepcopy(row.plan)
        changed["actions"][1]["payload"]["text"] = "未经授权的承诺"
        row.plan = changed
    task = transition(client, task, "resume", {"note": "已处理"})
    assert task["pending"]["kind"] == "authorization_block"
    assert "不一致" in task["pause_reason"]
    assert len(actions(task)) == 1


def test_executor_independently_blocks_unapproved_and_paused_actions(client):
    _, task = new_round(client)
    workflow = client.app.state.workflow
    with workflow.store.transaction() as session:
        workflow.store.round(session, task["id"]).status = "running"
    with pytest.raises(DomainError, match="尚未"):
        workflow.executor.perform(task["id"], task["plan"]["actions"][1])
    assert actions(workflow.detail(task["id"])) == []
    with workflow.store.transaction() as session:
        workflow.store.round(session, task["id"]).status = "awaiting_approval"
    task = transition(client, task, "decision", {"approved": True})
    with pytest.raises(DomainError, match="状态"):
        workflow.executor.perform(task["id"], task["plan"]["actions"][1])
    assert len(actions(workflow.detail(task["id"]))) == 1


def test_executor_rejects_changed_action_and_is_idempotent(client, clock):
    _, task = new_round(client)
    task = transition(client, task, "decision", {"approved": True, "ttl_seconds": 10})
    workflow = client.app.state.workflow
    workflow.store.resume(task["id"], "仅用于直接检验执行边界")
    changed = deepcopy(task["plan"]["actions"][1])
    changed["payload"]["text"] = "未经审核的内容"
    with pytest.raises(DomainError, match="不属于"):
        workflow.executor.perform(task["id"], changed)
    first = workflow.executor.perform(task["id"], task["plan"]["actions"][0])
    second = workflow.executor.perform(task["id"], task["plan"]["actions"][0])
    assert first == second
    assert len(actions(workflow.detail(task["id"]))) == 1
    clock.now += 11
    with pytest.raises(DomainError, match="过期"):
        workflow.executor.perform(task["id"], task["plan"]["actions"][0])


def test_revoked_authorization_cannot_be_reused(client):
    case_id, task = new_round(client)
    task = transition(client, task, "decision", {"approved": True})
    task = transition(client, task, "stop", {})
    new_task = client.post(f"/api/cases/{case_id}/rounds", json={}).json()
    workflow = client.app.state.workflow
    with workflow.store.transaction() as session:
        workflow.store.round(session, task["id"]).status = "running"
    with pytest.raises(DomainError, match="失效"):
        workflow.executor.perform(task["id"], task["plan"]["actions"][1])
    assert actions(new_task) == []


def test_rejected_authorization_never_allows_execution(client):
    _, task = new_round(client)
    task = transition(client, task, "decision", {"approved": False})
    workflow = client.app.state.workflow
    with workflow.store.transaction() as session:
        workflow.store.round(session, task["id"]).status = "running"
    with pytest.raises(DomainError, match="尚未"):
        workflow.executor.perform(task["id"], task["plan"]["actions"][1])


def test_illegal_and_duplicate_transitions_are_rejected(client):
    case_id, task = new_round(client)
    assert client.post(f"/api/cases/{case_id}/rounds", json={}).status_code == 409
    transition(client, task, "resume", {"note": "提前执行"}, expected=409)
    transition(client, task, "evaluation", {"outcome": "reached", "note": "提前结束"}, expected=409)
    task = transition(client, task, "decision", {"approved": True})
    transition(client, task, "decision", {"approved": True}, expected=409)
    assert len(actions(task)) == 1


def test_concurrent_approvals_only_resume_once(client):
    _, task = new_round(client)

    def approve(_):
        return client.post(
            f"/api/rounds/{task['id']}/decision", json={"approved": True}
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(approve, range(2)))
    assert sorted(statuses) == [200, 409]
    assert len(actions(client.get(f"/api/rounds/{task['id']}").json())) == 1


@pytest.mark.parametrize("phase", ["approval", "takeover", "evaluation"])
def test_checkpoint_and_business_state_survive_restart(tmp_path, clock, phase):
    with TestClient(create_app(tmp_path, clock)) as api:
        _, task = new_round(api, "none" if phase == "evaluation" else "captcha")
        if phase != "approval":
            task = transition(api, task, "decision", {"approved": True})
    with TestClient(create_app(tmp_path, clock)) as api:
        restored = api.get(f"/api/rounds/{task['id']}").json()
        assert restored["pending"]["kind"] == phase
        assert restored["events"] == task["events"]
        if phase == "approval":
            restored = transition(api, restored, "decision", {"approved": True})
        if restored["pending"]["kind"] == "takeover":
            restored = transition(api, restored, "resume", {"note": "重启后完成接管"})
        restored = transition(
            api, restored, "evaluation", {"outcome": "reached", "note": "执行完成"}
        )
        assert restored["status"] == "completed"
        assert len(actions(restored)) == 2


@pytest.mark.parametrize(
    "payload",
    [
        {"approved": True, "allowed_actions": []},
        {"approved": True, "allowed_actions": ["submit_complaint"]},
        {"approved": True, "allowed_actions": ["inspect_page", "inspect_page"]},
        {"approved": True, "ttl_seconds": 0},
        {"approved": True, "actor": "another-user"},
    ],
)
def test_invalid_authorization_inputs(client, payload):
    _, task = new_round(client)
    transition(client, task, "decision", payload, expected=422)
    assert actions(client.get(f"/api/rounds/{task['id']}").json()) == []


def test_missing_records_and_input_validation(client):
    assert client.get("/api/rounds/missing").status_code == 404
    assert client.get("/api/cases/missing").status_code == 404
    assert (
        client.post(
            "/api/cases",
            json={
                "title": " ",
                "description": "事实",
                "goal": "退款",
            },
        ).status_code
        == 422
    )


def test_cross_site_writes_and_unknown_hosts_are_rejected(client):
    body = {"title": "测试", "description": "事实", "goal": "退款"}
    assert (
        client.post(
            "/api/cases", json=body, headers={"Origin": "https://untrusted.example"}
        ).status_code
        == 403
    )
    assert (
        client.post("/api/cases", json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code
        == 403
    )
    assert client.get("/api/cases", headers={"Host": "untrusted.example"}).status_code == 400
    assert (
        client.post("/api/cases", json=body, headers={"Origin": "http://testserver"}).status_code
        == 201
    )


def test_health_and_ui(client):
    assert client.get("/health").json()["legacy_executor"] == "simulation"
    response = client.get("/")
    assert response.status_code == 200
    assert "有理" in response.text
