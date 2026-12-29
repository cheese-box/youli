import hashlib
import json
import threading
import time
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.models import Authorization, Base, Case, ExecutionEvent, TaskRound


class DomainError(Exception):
    def __init__(self, code, message, status_code=409):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def fingerprint(plan):
    encoded = json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def serialize(row):
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


class Store:
    def __init__(self, path, clock=time.time):
        self.clock = clock
        self.lock = threading.RLock()
        self.engine = create_engine(
            "sqlite:///" + path.as_posix(),
            connect_args={"check_same_thread": False, "timeout": 10},
        )

        @event.listens_for(self.engine, "connect")
        def configure(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA busy_timeout=10000")

        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def transaction(self):
        with self.lock, self.sessions.begin() as session:
            yield session

    def case(self, session, case_id):
        row = session.get(Case, case_id)
        if row is None:
            raise DomainError("not_found", "案件不存在", 404)
        return row

    def round(self, session, round_id):
        row = session.get(TaskRound, round_id)
        if row is None:
            raise DomainError("not_found", "任务轮次不存在", 404)
        return row

    def latest(self, session, case_id):
        return session.scalar(
            select(TaskRound)
            .where(TaskRound.case_id == case_id)
            .order_by(TaskRound.version.desc())
            .limit(1)
        )

    def auth(self, session, round_id):
        return session.scalar(select(Authorization).where(Authorization.round_id == round_id))

    def log(self, session, task, key, kind, details):
        previous = session.scalar(
            select(ExecutionEvent).where(
                ExecutionEvent.round_id == task.id, ExecutionEvent.key == key
            )
        )
        if previous is None:
            session.add(
                ExecutionEvent(
                    round_id=task.id,
                    key=key,
                    kind=kind,
                    details=details,
                    created_at=self.clock(),
                )
            )

    def set_status(self, task, status, reason=None):
        task.status = status
        task.pause_reason = reason
        task.updated_at = self.clock()

    def create_case(self, payload):
        with self.transaction() as session:
            row = Case(id=str(uuid4()), **payload, status="active", created_at=self.clock())
            session.add(row)
            session.flush()
            return serialize(row)

    def list_cases(self):
        with self.transaction() as session:
            return [
                serialize(row)
                for row in session.scalars(select(Case).order_by(Case.created_at.desc()))
            ]

    def case_detail(self, case_id):
        with self.transaction() as session:
            result = serialize(self.case(session, case_id))
            result["rounds"] = [
                serialize(row)
                for row in session.scalars(
                    select(TaskRound)
                    .where(TaskRound.case_id == case_id)
                    .order_by(TaskRound.version)
                )
            ]
            return result

    def create_round(self, case_id, payload):
        with self.transaction() as session:
            case = self.case(session, case_id)
            previous = self.latest(session, case_id)
            if previous is not None and previous.status != "replan_required":
                raise DomainError("round_active", "当前轮次尚未结束，或案件已完成")
            version = 1 if previous is None else previous.version + 1
            message = payload["message"] or (
                f"关于“{case.title}”：{case.description}\n"
                f"我的诉求是：{case.goal}。请核实并回复处理方案。"
            )
            plan = {
                "schema_version": 1,
                "version": version,
                "channel": "merchant",
                "summary": "查看模拟商家页面，并发送以下协商内容",
                "goal": case.goal,
                "executor": "simulation",
                "obstacle": payload["obstacle"],
                "actions": [
                    {
                        "id": "inspect",
                        "kind": "inspect_page",
                        "target": "simulation://merchant",
                        "payload": {},
                    },
                    {
                        "id": "message",
                        "kind": "send_message",
                        "target": "simulation://merchant",
                        "payload": {"text": message},
                    },
                ],
            }
            now = self.clock()
            row = TaskRound(
                id=str(uuid4()),
                case_id=case_id,
                version=version,
                status="awaiting_approval",
                plan=plan,
                plan_hash=fingerprint(plan),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            self.log(session, row, "created", "plan_created", {"version": version})
            return row.id

    def round_detail(self, round_id):
        with self.transaction() as session:
            task = self.round(session, round_id)
            result = serialize(task)
            auth = self.auth(session, round_id)
            result["authorization"] = serialize(auth) if auth else None
            result["events"] = [
                serialize(row)
                for row in session.scalars(
                    select(ExecutionEvent)
                    .where(ExecutionEvent.round_id == round_id)
                    .order_by(ExecutionEvent.id)
                )
            ]
            return result

    def decide(self, round_id, decision):
        with self.transaction() as session:
            task = self.round(session, round_id)
            approved = decision["approved"]
            existing = self.auth(session, round_id)
            # Graph 节点重放时沿用已提交的决定，绝不新增一次授权。
            if existing is not None:
                if (existing.decision == "approved") != approved:
                    raise DomainError("decision_conflict", "本轮已有不同的授权决定")
                return approved
            if task.status != "awaiting_approval":
                raise DomainError("invalid_state", "当前轮次不在待授权状态")
            actions = decision["allowed_actions"]
            if not approved:
                actions = []
            elif actions is None:
                actions = [action["kind"] for action in task.plan["actions"]]
            now = self.clock()
            session.add(
                Authorization(
                    id=str(uuid4()),
                    round_id=round_id,
                    case_id=task.case_id,
                    plan_version=task.version,
                    plan_hash=task.plan_hash,
                    actor="local-user",
                    decision="approved" if approved else "rejected",
                    allowed_actions=actions,
                    expires_at=now + decision["ttl_seconds"] if approved else None,
                    created_at=now,
                )
            )
            self.set_status(task, "running" if approved else "replan_required")
            self.log(
                session,
                task,
                "decision",
                "authorization_decided",
                {
                    "approved": approved,
                    "allowed_actions": actions,
                    "ttl_seconds": decision["ttl_seconds"] if approved else None,
                },
            )
            return approved

    def check_permission(self, session, task, action, required_status="running"):
        if task.status != required_status:
            raise DomainError("invalid_state", "任务当前状态不允许执行动作", 403)
        grant = self.auth(session, task.id)
        if grant is None or grant.decision != "approved":
            raise DomainError("not_authorized", "尚未获得本轮授权", 403)
        if grant.revoked_at is not None:
            raise DomainError("authorization_revoked", "本轮授权已失效", 403)
        if grant.expires_at <= self.clock():
            raise DomainError(
                "authorization_expired", "授权已过期，请停止本轮并重新授权新方案", 403
            )
        if (
            grant.case_id != task.case_id
            or grant.plan_version != task.version
            or grant.plan_hash != task.plan_hash
            or fingerprint(task.plan) != task.plan_hash
        ):
            raise DomainError("plan_changed", "方案与授权记录不一致", 403)
        latest = self.latest(session, task.case_id)
        if latest.id != task.id:
            raise DomainError("stale_round", "该轮次已被新的方案替代", 403)
        if action not in task.plan["actions"]:
            raise DomainError("action_changed", "动作不属于已批准的方案", 403)
        if action["kind"] not in grant.allowed_actions:
            raise DomainError("out_of_scope", "动作超出本轮授权范围", 403)
        return grant

    def pause(self, round_id, reason, key="takeover"):
        with self.transaction() as session:
            task = self.round(session, round_id)
            self.set_status(task, "paused", reason)
            self.log(session, task, key, "execution_paused", {"reason": reason})

    def resume(self, round_id, note):
        with self.transaction() as session:
            task = self.round(session, round_id)
            self.check_permission(session, task, task.plan["actions"][1], "paused")
            self.set_status(task, "running")
            self.log(session, task, "resumed", "execution_resumed", {"note": note})

    def await_evaluation(self, round_id):
        with self.transaction() as session:
            task = self.round(session, round_id)
            self.set_status(task, "awaiting_evaluation")
            self.log(session, task, "await_evaluation", "evaluation_requested", {})

    def finish(self, round_id, reached, note):
        with self.transaction() as session:
            task = self.round(session, round_id)
            self.set_status(task, "completed" if reached else "replan_required")
            self.case(session, task.case_id).status = "completed" if reached else "active"
            grant = self.auth(session, round_id)
            if grant is not None and grant.decision == "approved" and grant.revoked_at is None:
                grant.revoked_at = self.clock()
                grant.revocation_reason = "completed" if reached else "replan_required"
            self.log(
                session,
                task,
                "finished",
                "round_finished",
                {
                    "outcome": "reached" if reached else "unmet",
                    "note": note,
                },
            )


class SimulationExecutor:
    """唯一的动作执行边界；M0 不产生外部副作用。"""

    def __init__(self, store):
        self.store = store

    def perform(self, round_id, action):
        with self.store.transaction() as session:
            task = self.store.round(session, round_id)
            self.store.check_permission(session, task, action)
            if task.plan["executor"] != "simulation" or action["kind"] not in {
                "inspect_page",
                "send_message",
            }:
                raise DomainError("unsupported_action", "M0 仅支持模拟页面查看和模拟发送", 403)
            key = "executed:" + action["id"]
            previous = session.scalar(
                select(ExecutionEvent).where(
                    ExecutionEvent.round_id == round_id, ExecutionEvent.key == key
                )
            )
            if previous is not None:
                return previous.details["result"]
            result = {
                "simulated": True,
                "action_id": action["id"],
                "message": "已查看模拟商家页面"
                if action["kind"] == "inspect_page"
                else "协商消息已记录到模拟执行器，未向真实商家发送",
            }
            self.store.log(
                session,
                task,
                key,
                "action_executed",
                {
                    "action": action,
                    "result": result,
                },
            )
            return result
